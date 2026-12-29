import unittest

try:
    import torch
except ModuleNotFoundError as error:
    if error.name != "torch":
        raise
    raise unittest.SkipTest("policy tests require PyTorch") from error

from dk2agent.policy import (
    CentralValue,
    LegalOrders,
    MaskedOrders,
    OrderKind,
    OrderLogits,
    Orders,
    SharedActor,
    behavior_cloning_loss,
    ppo_loss,
)


class PolicyTests(unittest.TestCase):
    def test_empty_payload_masks_allow_noop_only(self):
        blocked = torch.zeros(1, 1, 2, dtype=torch.bool)
        legal = LegalOrders(blocked[..., 0], blocked, blocked, blocked)
        logits = OrderLogits(torch.ones(1, 1, 5), blocked.float(), blocked.float(), blocked.float())
        distribution = MaskedOrders(logits, legal)
        choice = distribution.sample()
        self.assertEqual(choice.kind.item(), OrderKind.NOOP)
        self.assertEqual(choice.choice.item(), 0)
        self.assertEqual(distribution.entropy().item(), 0)
        self.assertEqual(distribution.log_prob(choice).item(), 0)

    def test_masked_target_never_selected_and_rejected_as_expert(self):
        legal_pair = torch.tensor([[[False, True]]])
        blocked = torch.zeros_like(legal_pair)
        legal = LegalOrders(blocked[..., 0], legal_pair, blocked, blocked)
        kinds = torch.tensor([[[-10., 5., 10., 20., 20.]]])
        logits = OrderLogits(kinds, legal_pair.float(), blocked.float(), blocked.float())
        distribution = MaskedOrders(logits, legal)
        choice = distribution.greedy()
        self.assertEqual(choice.kind.item(), OrderKind.MOVE)
        self.assertEqual(choice.choice.item(), 1)
        valid = torch.ones(1, 1, dtype=torch.bool)
        invalid_expert = Orders(choice.kind, torch.zeros_like(choice.choice))
        with self.assertRaisesRegex(ValueError, "legal expert actions"):
            behavior_cloning_loss(distribution, invalid_expert, valid)

    def test_recurrent_update_and_critic_train_with_padded_sequences(self):
        torch.manual_seed(7)
        actor = SharedActor(9, 2, 4, grid_size=8, door_choices=3, throw_items=2)
        critic = CentralValue(5)
        rasters = torch.randn(2, 3, 9, 8, 8)
        features = torch.randn(2, 3, 2)
        troopers = torch.tensor([1, 2])
        logits, hidden = actor(rasters, features, troopers)
        self.assertEqual(hidden.shape, (1, 2, 256))
        first, at_boundary = actor(rasters[:, :2], features[:, :2], troopers)
        last, _ = actor(rasters[:, 2:], features[:, 2:], troopers, at_boundary)
        torch.testing.assert_close(torch.cat((first.kind, last.kind), dim=1), logits.kind)

        legal = LegalOrders(
            torch.ones(2, 3, dtype=torch.bool),
            torch.ones_like(logits.move, dtype=torch.bool),
            torch.zeros_like(logits.door, dtype=torch.bool),
            torch.zeros_like(logits.throw, dtype=torch.bool),
        )
        policy = MaskedOrders(logits, legal)
        with torch.no_grad():
            prior = MaskedOrders(logits, legal)
            taken = prior.sample()
            old_log_prob = prior.log_prob(taken)
        valid = torch.tensor([[True, True, True], [True, True, False]])
        taken = Orders(taken.kind.masked_fill(~valid, -1), taken.choice.masked_fill(~valid, -1))
        torch.testing.assert_close(policy.kl_to(prior), torch.zeros_like(old_log_prob))
        self.assertTrue(torch.isfinite(behavior_cloning_loss(policy, taken, valid)))
        loss = ppo_loss(
            policy,
            taken,
            old_log_prob,
            torch.randn(2, 3),
            critic(torch.randn(2, 3, 5)),
            torch.randn(2, 3),
            valid,
            entropy_weight=0.01,
            bc_prior=prior,
            bc_weight=0.1,
        )
        self.assertTrue(torch.isfinite(loss))
        loss.backward()
        for parameters in actor.parameters(), critic.parameters():
            self.assertTrue(all(p.grad is not None and torch.isfinite(p.grad).all() for p in parameters))


if __name__ == "__main__":
    unittest.main()
