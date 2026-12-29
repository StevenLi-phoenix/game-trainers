"""GAE and recurrent minibatch indexing for already recorded trajectories."""

from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
from statistics import fmean, pstdev


@dataclass(frozen=True, slots=True)
class Transition:
    episode_id: str
    reward: float
    value: float
    next_value: float | None
    terminated: bool = False
    truncated: bool = False
    reset_before: bool = False

    def __post_init__(self) -> None:
        if type(self.episode_id) is not str or not self.episode_id.strip():
            raise ValueError("episode_id must be a nonempty string")
        if not isfinite(self.reward) or not isfinite(self.value):
            raise ValueError("reward and value must be finite")
        if self.next_value is None:
            if not self.terminated:
                raise ValueError("a nonterminal transition requires next_value")
        elif not isfinite(self.next_value):
            raise ValueError("next_value must be finite")


def _continues(current: Transition | None, following: Transition | None) -> bool:
    return (
        current is not None
        and following is not None
        and not current.terminated
        and not current.truncated
        and not following.reset_before
        and current.episode_id == following.episode_id
    )


@dataclass(frozen=True, slots=True)
class AdvantageBatch:
    advantages: tuple[tuple[float | None, ...], ...]
    returns: tuple[tuple[float | None, ...], ...]


def generalized_advantage_estimate(
    batch: Sequence[Sequence[Transition | None]],
    *,
    gamma: float,
    gae_lambda: float,
) -> AdvantageBatch:
    """Compute GAE per stream. None slots are padding and cut the trace.

    Truncations and collection boundaries bootstrap from the actual successor
    observation before any reset. Only a true terminal discards its bootstrap.
    """
    if not 0 <= gamma <= 1 or not 0 <= gae_lambda <= 1:
        raise ValueError("gamma and gae_lambda must be between zero and one")
    trace_discount = gamma * gae_lambda
    advantages = []
    returns = []
    for stream in batch:
        stream_advantages: list[float | None] = [None] * len(stream)
        stream_returns: list[float | None] = [None] * len(stream)
        following: Transition | None = None
        trace = 0.0
        for index in range(len(stream) - 1, -1, -1):
            current = stream[index]
            if not _continues(current, following):
                trace = 0.0
            following = current
            if current is None:
                continue
            bootstrap = 0.0 if current.terminated else current.next_value
            assert bootstrap is not None
            delta = current.reward + gamma * bootstrap - current.value
            trace = delta + trace_discount * trace
            stream_advantages[index] = trace
            stream_returns[index] = trace + current.value
        advantages.append(tuple(stream_advantages))
        returns.append(tuple(stream_returns))
    return AdvantageBatch(tuple(advantages), tuple(returns))


def normalize_advantages(
    batch: Sequence[Sequence[float | None]], *, epsilon: float = 1e-8,
) -> tuple[tuple[float | None, ...], ...]:
    """Normalize all valid entries together with population standard deviation."""
    if not isfinite(epsilon) or epsilon <= 0:
        raise ValueError("epsilon must be finite and positive")
    samples = [value for row in batch for value in row if value is not None]
    if not samples:
        return tuple(tuple(row) for row in batch)
    if any(not isfinite(value) for value in samples):
        raise ValueError("valid advantages must be finite")
    mean = fmean(samples)
    deviation = max(pstdev(samples, mu=mean), epsilon)
    return tuple(
        tuple(None if value is None else (value - mean) / deviation for value in row)
        for row in batch
    )


@dataclass(frozen=True, slots=True)
class RecurrentChunk:
    stream: int
    start: int
    stop: int
    padded_size: int

    @property
    def indices(self) -> tuple[int | None, ...]:
        size = self.stop - self.start
        return tuple(range(self.start, self.stop)) + (None,) * (self.padded_size - size)

    @property
    def valid_mask(self) -> tuple[bool, ...]:
        size = self.stop - self.start
        return (True,) * size + (False,) * (self.padded_size - size)

    @property
    def initial_hidden_state_index(self) -> tuple[int, int]:
        """Address the saved pre-action hidden state for this chunk's first step."""
        return self.stream, self.start


def recurrent_chunks(
    batch: Sequence[Sequence[Transition | None]], *, chunk_size: int,
) -> tuple[RecurrentChunk, ...]:
    """Index contiguous sequences without bridging gaps or episode boundaries."""
    if type(chunk_size) is not int or chunk_size <= 0:
        raise ValueError("chunk_size must be a positive integer")
    chunks = []
    for stream_index, stream in enumerate(batch):
        start: int | None = None
        previous: Transition | None = None
        for index, current in enumerate(stream):
            if start is not None and (
                index - start == chunk_size or not _continues(previous, current)
            ):
                chunks.append(RecurrentChunk(stream_index, start, index, chunk_size))
                start = None
            if current is not None and start is None:
                start = index
            previous = current
        if start is not None:
            chunks.append(RecurrentChunk(stream_index, start, len(stream), chunk_size))
    return tuple(chunks)
