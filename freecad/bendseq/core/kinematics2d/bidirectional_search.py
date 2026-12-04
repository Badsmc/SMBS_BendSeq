"""Experimental bidirectional shortest-path search for bend planning.

This module coordinates two searches over one directed state graph. Callers
provide real forward and predecessor transitions. A backward edge must describe
the same physical forward transition in reverse traversal, with its original
forward cost. No geometric feasibility is inferred here: callers must validate
transitions with the existing BendSeq screening and replay pipeline.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from heapq import heappop, heappush
from itertools import count
from math import inf, isfinite
from time import perf_counter
from typing import Any, Callable, Iterable


class SearchStatus(str, Enum):
    FOUND = "FOUND"
    NO_PATH = "NO_PATH"
    LIMIT_REACHED = "LIMIT_REACHED"


@dataclass(frozen=True)
class SearchEdge:
    """Adjacent state, forward action, and original forward transition cost.

    expand_backward(current) yields predecessor states. Its action still
    describes predecessor -> current in the original forward direction.
    """
    state: Any
    action: Any
    cost: float


@dataclass(frozen=True)
class SearchResult:
    status: SearchStatus
    states: tuple[Any, ...]
    actions: tuple[Any, ...]
    total_cost: float | None
    optimal: bool
    meeting_key: Any
    expanded_forward: int
    expanded_backward: int
    discovered_forward: int
    discovered_backward: int
    elapsed_seconds: float
    message: str

    @property
    def found(self) -> bool:
        return bool(self.states)


def bidirectional_dijkstra(
    start_state: Any,
    goal_state: Any,
    *,
    state_key: Callable[[Any], Any],
    expand_forward: Callable[[Any], Iterable[SearchEdge]],
    expand_backward: Callable[[Any], Iterable[SearchEdge]],
    max_expansions: int = 10000,
    time_limit_s: float = 10.0,
    clock: Callable[[], float] = perf_counter,
    epsilon: float = 1e-12,
) -> SearchResult:
    """Find a minimum-cost route in a directed graph using two Dijkstra fronts.

    Backward expansion must enumerate genuine predecessor states and return
    the cost of the corresponding original forward edge. All edge costs must
    be finite and non-negative.

    State keys must be hashable and distinguish states whenever future
    feasibility or cost differs. A key based only on completed bend IDs is
    unsafe if staged angles, orientation, tooling, station, backgauge, bend
    shift, or another path-dependent value changes future transitions.

    A route found after a resource limit is returned as non-optimal.
    """
    if not callable(state_key) or not callable(expand_forward) or not callable(expand_backward):
        raise TypeError("state_key and expansion callbacks must be callable")
    if type(max_expansions) is not int or max_expansions < 1:
        raise ValueError("max_expansions must be a positive integer")
    if (isinstance(time_limit_s, bool) or not isinstance(time_limit_s, (int, float))
            or not isfinite(float(time_limit_s)) or time_limit_s <= 0):
        raise ValueError("time_limit_s must be finite and positive")
    if (isinstance(epsilon, bool) or not isinstance(epsilon, (int, float))
            or not isfinite(float(epsilon)) or epsilon < 0):
        raise ValueError("epsilon must be finite and non-negative")

    started = clock()
    epsilon = float(epsilon)
    start_key, goal_key = state_key(start_state), state_key(goal_state)
    hash(start_key)
    hash(goal_key)
    if start_key == goal_key:
        return SearchResult(
            SearchStatus.FOUND, (start_state,), (), 0.0, True, start_key,
            0, 0, 1, 1, max(0.0, clock() - started), "start_equals_goal",
        )

    serial = count()
    forward_heap = [(0.0, next(serial), start_key)]
    backward_heap = [(0.0, next(serial), goal_key)]
    forward_dist, backward_dist = {start_key: 0.0}, {goal_key: 0.0}
    forward_states, backward_states = {start_key: start_state}, {goal_key: goal_state}
    forward_parent = {}
    next_backward = {}
    settled_forward, settled_backward = set(), set()
    expanded_forward = expanded_backward = 0
    best_cost, best_meeting, limited = inf, None, False
    # Equal-cost frontiers are common in bend planning because each bend
    # initially has unit cost. Alternate ties so one side cannot consume an
    # entire same-depth layer before the opposite side gets another turn.
    prefer_forward_on_tie = True

    def clean(heap, distances):
        while heap and heap[0][0] > distances.get(heap[0][2], inf) + epsilon:
            heappop(heap)
        return heap[0][0] if heap else inf

    def consider(key):
        nonlocal best_cost, best_meeting
        if key in forward_dist and key in backward_dist:
            candidate = forward_dist[key] + backward_dist[key]
            if candidate + epsilon < best_cost:
                best_cost, best_meeting = candidate, key

    def reconstruct():
        if best_meeting is None:
            return (), ()
        left_states, left_actions = [forward_states[best_meeting]], []
        key = best_meeting
        while key != start_key:
            previous, action = forward_parent[key]
            left_actions.append(action)
            left_states.append(forward_states[previous])
            key = previous
        left_states.reverse()
        left_actions.reverse()
        right_states, right_actions = [], []
        key = best_meeting
        while key != goal_key:
            following, action = next_backward[key]
            right_actions.append(action)
            right_states.append(backward_states[following])
            key = following
        return tuple(left_states + right_states), tuple(left_actions + right_actions)

    while forward_heap and backward_heap:
        min_forward = clean(forward_heap, forward_dist)
        min_backward = clean(backward_heap, backward_dist)
        if not forward_heap or not backward_heap:
            break
        if best_meeting is not None and min_forward + min_backward >= best_cost - epsilon:
            break
        if (expanded_forward + expanded_backward >= max_expansions
                or clock() - started >= time_limit_s):
            limited = True
            break

        choose_forward = min_forward < min_backward
        if abs(min_forward - min_backward) <= epsilon:
            choose_forward = prefer_forward_on_tie
            prefer_forward_on_tie = not prefer_forward_on_tie

        if choose_forward:
            distance, _, key = heappop(forward_heap)
            if key in settled_forward or distance > forward_dist.get(key, inf) + epsilon:
                continue
            settled_forward.add(key)
            expanded_forward += 1
            consider(key)
            for edge in expand_forward(forward_states[key]):
                if not isinstance(edge, SearchEdge):
                    raise TypeError("expansion callbacks must yield SearchEdge objects")
                cost = edge.cost
                if (isinstance(cost, bool) or not isinstance(cost, (int, float))
                        or not isfinite(float(cost)) or cost < 0):
                    raise ValueError("edge costs must be finite and non-negative")
                adjacent_key = state_key(edge.state)
                hash(adjacent_key)
                candidate = distance + float(cost)
                if candidate + epsilon < forward_dist.get(adjacent_key, inf):
                    forward_dist[adjacent_key] = candidate
                    forward_states[adjacent_key] = edge.state
                    forward_parent[adjacent_key] = (key, edge.action)
                    heappush(forward_heap, (candidate, next(serial), adjacent_key))
                consider(adjacent_key)
        else:
            distance, _, key = heappop(backward_heap)
            if key in settled_backward or distance > backward_dist.get(key, inf) + epsilon:
                continue
            settled_backward.add(key)
            expanded_backward += 1
            consider(key)
            for edge in expand_backward(backward_states[key]):
                if not isinstance(edge, SearchEdge):
                    raise TypeError("expansion callbacks must yield SearchEdge objects")
                cost = edge.cost
                if (isinstance(cost, bool) or not isinstance(cost, (int, float))
                        or not isfinite(float(cost)) or cost < 0):
                    raise ValueError("edge costs must be finite and non-negative")
                predecessor_key = state_key(edge.state)
                hash(predecessor_key)
                candidate = distance + float(cost)
                if candidate + epsilon < backward_dist.get(predecessor_key, inf):
                    backward_dist[predecessor_key] = candidate
                    backward_states[predecessor_key] = edge.state
                    next_backward[predecessor_key] = (key, edge.action)
                    heappush(backward_heap, (candidate, next(serial), predecessor_key))
                consider(predecessor_key)

    states, actions = reconstruct()
    elapsed = max(0.0, clock() - started)
    if best_meeting is not None:
        status = SearchStatus.LIMIT_REACHED if limited else SearchStatus.FOUND
        message = "resource_limit_reached_with_best_route" if limited else "optimal_route_proven"
        return SearchResult(
            status, states, actions, float(best_cost), not limited, best_meeting,
            expanded_forward, expanded_backward,
            len(forward_dist), len(backward_dist), elapsed, message,
        )
    status = SearchStatus.LIMIT_REACHED if limited else SearchStatus.NO_PATH
    message = "resource_limit_reached_without_route" if limited else "frontiers_exhausted"
    return SearchResult(
        status, (), (), None, False, None, expanded_forward, expanded_backward,
        len(forward_dist), len(backward_dist), elapsed, message,
    )
