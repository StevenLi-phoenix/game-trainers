import unittest

from dk2agent.rollout import (
    Transition,
    generalized_advantage_estimate,
    normalize_advantages,
    recurrent_chunks,
)


class AdvantageTests(unittest.TestCase):
    def test_trace_accumulates_inside_an_episode_and_terminal_has_no_bootstrap(self) -> None:
        batch = [[
            Transition("a", 1, 1, 2),
            Transition("a", 6, 2, 100, terminated=True),
            Transition("b", 10, 0, None, terminated=True),
        ]]
        result = generalized_advantage_estimate(batch, gamma=0.5, gae_lambda=0.5)
        self.assertEqual(result.advantages, ((2.0, 4.0, 10.0),))
        self.assertEqual(result.returns, ((3.0, 6.0, 10.0),))

    def test_truncation_resets_and_padding_cut_only_the_trace(self) -> None:
        batch = [[
            Transition("a", 1, 1, 4, truncated=True),
            Transition("a", 10, 0, 6),
            Transition("a", 20, 1, 8, reset_before=True),
            None,
            Transition("b", 7, 1, 2),
        ], [None, Transition("a", 3, 0, None, terminated=True)]]
        result = generalized_advantage_estimate(batch, gamma=0.5, gae_lambda=1)
        self.assertEqual(result.advantages, ((2.0, 13.0, 23.0, None, 7.0), (None, 3.0)))
        self.assertEqual(result.returns, ((3.0, 13.0, 24.0, None, 8.0), (None, 3.0)))

    def test_episode_id_change_bounds_trace_without_losing_bootstrap(self) -> None:
        batch = [[Transition("a", 0, 0, 8), Transition("b", 10, 0, 0)]]
        result = generalized_advantage_estimate(batch, gamma=0.5, gae_lambda=1)
        self.assertEqual(result.advantages, ((4.0, 10.0),))

    def test_truncation_requires_value_of_the_final_observation(self) -> None:
        with self.assertRaisesRegex(ValueError, "next_value"):
            Transition("a", 0, 0, None, truncated=True)

    def test_normalization_excludes_padding_and_handles_constant_batches(self) -> None:
        self.assertEqual(normalize_advantages([[1, None], [3]]), ((-1.0, None), (1.0,)))
        self.assertEqual(normalize_advantages([[7, 7, None]]), ((0.0, 0.0, None),))
        self.assertEqual(normalize_advantages([[None], []]), ((None,), ()))


class RecurrentChunkTests(unittest.TestCase):
    def test_chunks_stay_in_one_episode_and_index_pre_action_hidden_state(self) -> None:
        a = Transition("a", 0, 0, 0)
        b = Transition("b", 0, 0, 0)
        batch = [[
            a, a, a,
            b, Transition("b", 0, 0, 0, truncated=True),
            b, None, b, Transition("b", 0, 0, 0, reset_before=True), b,
            Transition("b", 0, 0, None, terminated=True), b,
        ], [None, a], []]
        chunks = recurrent_chunks(batch, chunk_size=2)
        self.assertEqual(
            [(chunk.stream, chunk.indices) for chunk in chunks],
            [
                (0, (0, 1)), (0, (2, None)), (0, (3, 4)), (0, (5, None)),
                (0, (7, None)), (0, (8, 9)), (0, (10, None)), (0, (11, None)),
                (1, (1, None)),
            ],
        )
        self.assertEqual(chunks[1].valid_mask, (True, False))
        self.assertEqual(chunks[1].initial_hidden_state_index, (0, 2))
        self.assertEqual(chunks[-1].initial_hidden_state_index, (1, 1))

    def test_empty_and_single_step_batches(self) -> None:
        transition = Transition("a", 0, 0, 0)
        self.assertEqual(recurrent_chunks([[None], []], chunk_size=2), ())
        chunks = recurrent_chunks([[transition, transition]], chunk_size=1)
        self.assertEqual([chunk.indices for chunk in chunks], [(0,), (1,)])
        with self.assertRaises(ValueError):
            recurrent_chunks([], chunk_size=0)
