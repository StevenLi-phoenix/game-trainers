"""Untrained recurrent actor, centralized critic and masked learning objectives."""

from dataclasses import dataclass
from enum import IntEnum

import torch
from torch import Tensor, nn
from torch.distributions import Categorical


class OrderKind(IntEnum):
    NOOP = 0
    STOP = 1
    MOVE = 2
    DOOR = 3
    THROW = 4


@dataclass(frozen=True, slots=True)
class Orders:
    kind: Tensor
    choice: Tensor


@dataclass(frozen=True, slots=True)
class LegalOrders:
    """Boolean masks for stop, grid cells, door/verb pairs and item/cell pairs."""

    stop: Tensor
    move: Tensor
    door: Tensor
    throw: Tensor


@dataclass(frozen=True, slots=True)
class OrderLogits:
    kind: Tensor
    move: Tensor
    door: Tensor
    throw: Tensor


def _conditional(logits: Tensor, legal: Tensor) -> Categorical:
    if logits.shape != legal.shape or legal.dtype != torch.bool or not logits.size(-1):
        raise ValueError("each order head requires a matching boolean mask")
    # The root mask disables empty branches. A dummy entry keeps their
    # conditional distributions finite even in a padded recurrent batch.
    support = legal.clone()
    support[..., 0] |= ~legal.any(dim=-1)
    return Categorical(logits=logits.masked_fill(~support, -torch.inf))


def _kl_on_shared_support(policy: Categorical, prior: Categorical) -> Tensor:
    excluded = torch.isneginf(policy.logits)
    policy_log_prob = policy.logits.masked_fill(excluded, 0)
    prior_log_prob = prior.logits.detach().masked_fill(excluded, 0)
    return (policy.probs * (policy_log_prob - prior_log_prob)).sum(dim=-1)


class MaskedOrders:
    def __init__(self, logits: OrderLogits, legal: LegalOrders) -> None:
        self.legal = legal
        self.branches = (
            (OrderKind.MOVE, _conditional(logits.move, legal.move)),
            (OrderKind.DOOR, _conditional(logits.door, legal.door)),
            (OrderKind.THROW, _conditional(logits.throw, legal.throw)),
        )
        root_mask = torch.stack(
            (
                torch.ones_like(legal.stop),
                legal.stop,
                legal.move.any(dim=-1),
                legal.door.any(dim=-1),
                legal.throw.any(dim=-1),
            ),
            dim=-1,
        )
        self.kinds = _conditional(logits.kind, root_mask)

    def sample(self) -> Orders:
        kind = self.kinds.sample()
        choice = torch.zeros_like(kind)
        for key, branch in self.branches:
            choice = torch.where(kind == key, branch.sample(), choice)
        return Orders(kind, choice)

    def greedy(self) -> Orders:
        scores = self.kinds.logits.clone()
        best: dict[OrderKind, Tensor] = {}
        for key, branch in self.branches:
            bonus, best[key] = branch.logits.max(dim=-1)
            scores[..., key] += bonus
        kind = scores.argmax(dim=-1)
        choice = torch.zeros_like(kind)
        for key, target in best.items():
            choice = torch.where(kind == key, target, choice)
        return Orders(kind, choice)

    def log_prob(self, orders: Orders) -> Tensor:
        score = self.kinds.log_prob(orders.kind)
        for key, branch in self.branches:
            active = orders.kind == key
            target = torch.where(active, orders.choice, 0)
            score = score + torch.where(active, branch.log_prob(target), 0)
        return score

    def entropy(self) -> Tensor:
        entropy = self.kinds.entropy()
        for key, branch in self.branches:
            entropy = entropy + self.kinds.probs[..., key] * branch.entropy()
        return entropy

    def kl_to(self, prior: "MaskedOrders") -> Tensor:
        if any(
            not torch.equal(getattr(self.legal, name), getattr(prior.legal, name))
            for name in ("stop", "move", "door", "throw")
        ):
            raise ValueError("actor and BC must use the same legal actions")
        divergence = _kl_on_shared_support(self.kinds, prior.kinds)
        for (key, branch), (_, reference) in zip(self.branches, prior.branches, strict=True):
            divergence = divergence + self.kinds.probs[..., key] * _kl_on_shared_support(branch, reference)
        return divergence


class SharedActor(nn.Module):
    """Each batch row is one trooper sequence. Each grid index is row-major."""

    def __init__(
        self,
        raster_channels: int,
        feature_count: int,
        max_troopers: int,
        *,
        grid_size: int = 64,
        door_choices: int,
        throw_items: int,
    ) -> None:
        super().__init__()
        self.grid_size = grid_size
        self.encoder = nn.Sequential(
            nn.Conv2d(raster_channels, 16, kernel_size=5, stride=2, padding=2),
            nn.ReLU(),
            nn.Conv2d(16, 32, kernel_size=3, stride=2, padding=1),
            nn.ReLU(),
            nn.AdaptiveAvgPool2d(4),
            nn.Flatten(),
        )
        self.trooper_embedding = nn.Embedding(max_troopers, 16)
        self.project = nn.Sequential(nn.Linear(512 + 16 + feature_count, 256), nn.ReLU())
        self.recurrent = nn.GRU(256, 256, batch_first=True)
        cells = grid_size * grid_size
        self.kind = nn.Linear(256, len(OrderKind))
        self.move = nn.Linear(256, cells)
        self.door = nn.Linear(256, door_choices)
        self.throw = nn.Linear(256, throw_items * cells)

    def forward(
        self,
        rasters: Tensor,
        features: Tensor,
        trooper_ids: Tensor,
        hidden: Tensor | None = None,
    ) -> tuple[OrderLogits, Tensor]:
        batch, length = rasters.shape[:2]
        if rasters.shape[-2:] != (self.grid_size, self.grid_size):
            raise ValueError("rasters must match the actor grid size")
        spatial = self.encoder(rasters.flatten(0, 1)).reshape(batch, length, 512)
        identity = self.trooper_embedding(trooper_ids).unsqueeze(1).expand(-1, length, -1)
        inputs = self.project(torch.cat((spatial, features, identity), dim=-1))
        sequence, hidden = self.recurrent(inputs, hidden)
        return OrderLogits(self.kind(sequence), self.move(sequence), self.door(sequence), self.throw(sequence)), hidden


class CentralValue(nn.Module):
    """Training-only network. Its inputs and weights never enter SharedActor."""

    def __init__(self, feature_count: int) -> None:
        super().__init__()
        self.network = nn.Sequential(nn.Linear(feature_count, 256), nn.ReLU(), nn.Linear(256, 1))

    def forward(self, inputs: Tensor) -> Tensor:
        return self.network(inputs).squeeze(-1)


def _valid_log_prob(policy: MaskedOrders, orders: Orders, valid: Tensor) -> Tensor:
    if valid.dtype != torch.bool or valid.shape != orders.kind.shape or valid.shape != orders.choice.shape:
        raise ValueError("recorded orders need a matching boolean validity mask")
    padded = Orders(orders.kind.masked_fill(~valid, OrderKind.NOOP), orders.choice.masked_fill(~valid, 0))
    return policy.log_prob(padded)[valid]


def behavior_cloning_loss(policy: MaskedOrders, expert: Orders, valid: Tensor) -> Tensor:
    samples = _valid_log_prob(policy, expert, valid)
    if not samples.numel() or not torch.isfinite(samples).all():
        raise ValueError("BC needs at least one valid sample and legal expert actions")
    return -samples.mean()


def ppo_loss(
    policy: MaskedOrders,
    taken: Orders,
    old_log_prob: Tensor,
    advantages: Tensor,
    value: Tensor,
    returns: Tensor,
    valid: Tensor,
    *,
    clip: float = 0.2,
    entropy_weight: float,
    bc_prior: MaskedOrders | None = None,
    bc_weight: float = 0.0,
) -> Tensor:
    log_prob = _valid_log_prob(policy, taken, valid)
    if not log_prob.numel() or not torch.isfinite(log_prob).all():
        raise ValueError("PPO needs at least one valid sample and legal recorded actions")
    advantage = advantages[valid].detach()
    advantage = (advantage - advantage.mean()) / advantage.std(unbiased=False).clamp_min(1e-8)
    ratio = (log_prob - old_log_prob[valid].detach()).exp()
    update = torch.minimum(ratio * advantage, ratio.clamp(1 - clip, 1 + clip) * advantage)
    value_loss = (value[valid] - returns[valid].detach()).square().mean()
    loss = -update.mean() + 0.5 * value_loss - entropy_weight * policy.entropy()[valid].mean()
    if bc_weight:
        if bc_prior is None:
            raise ValueError("a positive BC penalty needs a frozen BC policy")
        loss = loss + bc_weight * policy.kl_to(bc_prior)[valid].mean()
    return loss
