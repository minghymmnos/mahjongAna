"""Neural network definition compatible with the Mortal model checkpoints.

The layer names must remain compatible with the checkpoints shipped in
``vendor/models``; the architecture itself is implementation detail.
"""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Optional

import numpy as np
import torch
from torch import nn

from .native import load_engine_lib


class ChannelAttention(nn.Module):
    def __init__(self, channels: int, ratio: int = 16, actv_builder=None, bias: bool = True):
        super().__init__()
        self.shared_mlp = nn.Sequential(
            nn.Linear(channels, channels // ratio, bias=bias),
            nn.ReLU(),
            nn.Linear(channels // ratio, channels, bias=bias),
        )
        if bias:
            for module in self.modules():
                if isinstance(module, nn.Linear):
                    nn.init.constant_(module.bias, 0)

    def forward(self, x):
        avg = self.shared_mlp(x.mean(-1))
        peak = self.shared_mlp(x.amax(-1))
        return (avg + peak).sigmoid().unsqueeze(-1) * x


class ResBlock(nn.Module):
    def __init__(self, channels, norm_builder, actv_builder, pre_actv=False):
        super().__init__()
        self.pre_actv = pre_actv
        if pre_actv:
            self.res_unit = nn.Sequential(
                norm_builder(), actv_builder(),
                nn.Conv1d(channels, channels, 3, padding=1, bias=False),
                norm_builder(), actv_builder(),
                nn.Conv1d(channels, channels, 3, padding=1, bias=False),
            )
        else:
            self.res_unit = nn.Sequential(
                nn.Conv1d(channels, channels, 3, padding=1, bias=False),
                norm_builder(), actv_builder(),
                nn.Conv1d(channels, channels, 3, padding=1, bias=False),
                norm_builder(),
            )
            self.actv = actv_builder()
        self.ca = ChannelAttention(channels, actv_builder=actv_builder, bias=True)

    def forward(self, x):
        out = self.res_unit(x)
        out = self.ca(out) + x
        return out if self.pre_actv else self.actv(out)


class ResNet(nn.Module):
    def __init__(self, in_channels, conv_channels, num_blocks, norm_builder, actv_builder, pre_actv):
        super().__init__()
        blocks = [
            ResBlock(conv_channels, norm_builder, actv_builder, pre_actv)
            for _ in range(num_blocks)
        ]
        layers = [nn.Conv1d(in_channels, conv_channels, 3, padding=1, bias=False)]
        layers += ([*blocks, norm_builder(), actv_builder()] if pre_actv
                   else [norm_builder(), actv_builder(), *blocks])
        layers += [
            nn.Conv1d(conv_channels, 32, 3, padding=1),
            actv_builder(),
            nn.Flatten(),
            nn.Linear(32 * 34, 1024),
        ]
        self.net = nn.Sequential(*layers)

    def forward(self, x):
        return self.net(x)


class Brain(nn.Module):
    def __init__(self, *, conv_channels, num_blocks, version: int,
                 is_oracle: bool = False, three_player: bool = False):
        super().__init__()
        self.version = version
        self.is_oracle = is_oracle
        lib = load_engine_lib(three_player)
        in_channels = lib.consts.obs_shape(version)[0]
        if is_oracle:
            in_channels += lib.consts.oracle_obs_shape(version)[0]

        norm_builder = partial(nn.BatchNorm1d, conv_channels, momentum=0.01)
        actv_builder = partial(nn.Mish, inplace=True)
        pre_actv = True

        if version == 1:
            actv_builder = partial(nn.ReLU, inplace=True)
            pre_actv = False
            self.latent_net = nn.Sequential(nn.Linear(1024, 512), nn.ReLU(inplace=True))
            self.mu_head = nn.Linear(512, 512)
            self.logsig_head = nn.Linear(512, 512)
        elif version in (3, 4):
            norm_builder = partial(nn.BatchNorm1d, conv_channels, momentum=0.01, eps=1e-3)
        elif version != 2:
            raise ValueError(f"Unsupported model version {version}")

        self.encoder = ResNet(
            in_channels, conv_channels, num_blocks,
            norm_builder=norm_builder, actv_builder=actv_builder, pre_actv=pre_actv,
        )
        self.actv = actv_builder()
        self._freeze_bn = False

    def forward(self, obs, invisible_obs: Optional[torch.Tensor] = None):
        if self.is_oracle:
            assert invisible_obs is not None
            obs = torch.cat((obs, invisible_obs), dim=1)
        phi = self.encoder(obs)
        if self.version == 1:
            latent = self.latent_net(phi)
            return self.mu_head(latent), self.logsig_head(latent)
        return self.actv(phi)

    def train(self, mode=True):
        super().train(mode)
        if self._freeze_bn:
            for module in self.modules():
                if isinstance(module, nn.BatchNorm1d):
                    module.eval()
        return self


class DQN(nn.Module):
    def __init__(self, version: int, three_player: bool = False):
        super().__init__()
        self.version = version
        lib = load_engine_lib(three_player)
        action_space = lib.consts.ACTION_SPACE
        if version == 1:
            self.v_head = nn.Linear(512, 1)
            self.a_head = nn.Linear(512, action_space)
        elif version in (2, 3):
            hidden = 512 if version == 2 else 256
            self.v_head = nn.Sequential(
                nn.Linear(1024, hidden), nn.Mish(inplace=True), nn.Linear(hidden, 1)
            )
            self.a_head = nn.Sequential(
                nn.Linear(1024, hidden), nn.Mish(inplace=True),
                nn.Linear(hidden, action_space),
            )
        elif version == 4:
            self.net = nn.Linear(1024, 1 + action_space)
            nn.init.constant_(self.net.bias, 0)
        else:
            raise ValueError(f"Unsupported model version {version}")

    def forward(self, phi, mask):
        if self.version == 4:
            v, a = self.net(phi).split((1, self.net.out_features - 1), dim=-1)
        else:
            v, a = self.v_head(phi), self.a_head(phi)
        mean = a.masked_fill(~mask, 0.0).sum(-1, keepdim=True) / mask.sum(-1, keepdim=True)
        return (v + a - mean).masked_fill(~mask, -torch.inf)


class MortalInference:
    """Small wrapper that performs a single batched inference step."""

    def __init__(self, brain: Brain, dqn: DQN, version: int, device: torch.device):
        self.brain = brain.to(device).eval()
        self.dqn = dqn.to(device).eval()
        self.version = version
        self.device = device
        self.engine_type = "mortal"
        self.name = "mortal"
        self.is_oracle = False
        self.stochastic_latent = False
        self.enable_amp = False
        self.enable_quick_eval = False
        self.enable_rule_based_agari_guard = False
        self.boltzmann_epsilon = 0
        self.boltzmann_temp = 1
        self.top_p = 1

    def react_batch(self, obs, masks, invisible_obs=None):
        """Interface expected by libriichi.mjai.Bot."""
        actions, q_values, kept_masks = self.react(obs, masks)
        greedy = [True] * len(actions)
        return actions, q_values, kept_masks, greedy

    @torch.no_grad()
    def react(self, obs, masks) -> tuple[list[int], list[list[float]], list[list[bool]]]:
        batch_obs = torch.as_tensor(np.asarray(obs), device=self.device)
        batch_masks = torch.as_tensor(np.asarray(masks), device=self.device, dtype=torch.bool)
        phi = self.brain(batch_obs)
        q_values = self.dqn(phi, batch_masks)
        actions = q_values.argmax(-1).tolist()
        return actions, q_values.tolist(), batch_masks.tolist()


def load_model(path: Path, three_player: bool = False, use_gpu: bool = False) -> MortalInference:
    """Load a Mortal checkpoint into the matching network architecture."""
    device = torch.device("cuda" if use_gpu and torch.cuda.is_available() else "cpu")
    state = torch.load(path, map_location=device, weights_only=False)
    config = state["config"]["control"]
    version = int(config["version"])
    net_cfg = state["config"]["resnet"]

    lib = load_engine_lib(three_player)
    action_space = lib.consts.ACTION_SPACE
    brain = Brain(
        conv_channels=net_cfg["conv_channels"],
        num_blocks=net_cfg["num_blocks"],
        version=version,
        three_player=three_player,
    )
    dqn = DQN(version, three_player)
    if version == 4:
        expected = 1 + action_space
        if dqn.net.out_features != expected:
            raise RuntimeError(f"DQN output mismatch: {dqn.net.out_features} != {expected}")
    brain.load_state_dict(state["mortal"])
    dqn.load_state_dict(state["current_dqn"])
    return MortalInference(brain, dqn, version, device)
