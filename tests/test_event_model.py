# -*- coding: utf-8 -*-
"""事件模型（6 字段实体状态）：状态域与归约。"""
from __future__ import annotations

import unittest

from backend.jobs import event_model


class EventModelTests(unittest.TestCase):
    def test_states_are_closed(self):
        self.assertIn("running", event_model.ENTITY_STATES["stage"])
        self.assertIn("rendered", event_model.ENTITY_STATES["material"])

    def test_reduce_keeps_latest_state_per_entity(self):
        recs = [
            {"entity": "stage", "to": "running", "stage": "content", "data": {}},
            {"entity": "stage", "to": "failed", "stage": "content", "data": {"reason": "x"}},
            {"entity": "stage", "to": "done", "stage": "content", "data": {}},
        ]
        states = event_model.reduce_states(recs)
        self.assertEqual(len(states), 1)
        self.assertEqual((states[0]["entity"], states[0]["stage"], states[0]["state"]),
                         ("stage", "content", "done"))


if __name__ == "__main__":
    unittest.main()
