"""Tests for the experimental bidirectional graph search."""
import unittest

from freecad.bendseq.core.kinematics2d.bidirectional_search import (
    SearchEdge, SearchStatus, bidirectional_dijkstra,
)


class BidirectionalDijkstraTests(unittest.TestCase):
    def make_graph(self, graph):
        reverse = {}
        for source, edges in graph.items():
            for target, action, cost in edges:
                reverse.setdefault(target, []).append((source, action, cost))

        def forward(node):
            return (SearchEdge(target, action, cost)
                    for target, action, cost in graph.get(node, ()))

        def backward(node):
            return (SearchEdge(source, action, cost)
                    for source, action, cost in reverse.get(node, ()))

        return forward, backward

    def search(self, graph, start="S", goal="G", **kwargs):
        forward, backward = self.make_graph(graph)
        return bidirectional_dijkstra(
            start, goal, state_key=lambda state: state,
            expand_forward=forward, expand_backward=backward, **kwargs,
        )

    def test_finds_minimum_cost_directed_route(self):
        graph = {
            "S": [("A", "S-A", 2), ("B", "S-B", 1)],
            "A": [("C", "A-C", 2)],
            "B": [("C", "B-C", 5), ("D", "B-D", 2)],
            "D": [("C", "D-C", 1)],
            "C": [("G", "C-G", 2)],
        }
        result = self.search(graph)
        self.assertEqual(result.status, SearchStatus.FOUND)
        self.assertTrue(result.optimal)
        self.assertEqual(result.total_cost, 6.0)
        self.assertEqual(result.states, ("S", "A", "C", "G"))
        self.assertEqual(result.actions, ("S-A", "A-C", "C-G"))

    def test_returns_no_path_when_frontiers_exhaust(self):
        result = self.search({"S": [("A", "S-A", 1)], "G": []})
        self.assertEqual(result.status, SearchStatus.NO_PATH)
        self.assertFalse(result.found)
        self.assertIsNone(result.total_cost)

    def test_limit_never_claims_optimality(self):
        graph = {
            "S": [("A", "S-A", 1), ("B", "S-B", 2)],
            "A": [("G", "A-G", 10)],
            "B": [("G", "B-G", 2)],
        }
        result = self.search(graph, max_expansions=1)
        self.assertEqual(result.status, SearchStatus.LIMIT_REACHED)
        self.assertFalse(result.optimal)

    def test_equal_frontier_ties_are_expanded_fairly(self):
        graph = {"S": [], "G": []}
        for index in range(10):
            forward_node = f"F{index}"
            backward_node = f"B{index}"
            graph["S"].append((forward_node, f"S-{forward_node}", 1))
            graph[backward_node] = [("G", f"{backward_node}-G", 1)]

        result = self.search(graph, max_expansions=6)
        self.assertEqual(result.status, SearchStatus.LIMIT_REACHED)
        self.assertEqual(result.expanded_forward, 3)
        self.assertEqual(result.expanded_backward, 3)

    def test_zero_cost_edges_and_start_equals_goal(self):
        result = self.search({"S": [("A", "S-A", 0)], "A": [("G", "A-G", 0)]})
        self.assertEqual(result.status, SearchStatus.FOUND)
        self.assertEqual(result.total_cost, 0.0)
        same = self.search({}, start="S", goal="S")
        self.assertEqual(same.states, ("S",))
        self.assertEqual(same.actions, ())

    def test_rejects_negative_edge_cost(self):
        with self.assertRaises(ValueError):
            self.search({"S": [("G", "S-G", -1)]})

    def test_state_key_must_be_hashable(self):
        forward, backward = self.make_graph({"S": []})
        with self.assertRaises(TypeError):
            bidirectional_dijkstra(
                "S", "G", state_key=lambda _state: [],
                expand_forward=forward, expand_backward=backward,
            )


if __name__ == "__main__":
    unittest.main()
