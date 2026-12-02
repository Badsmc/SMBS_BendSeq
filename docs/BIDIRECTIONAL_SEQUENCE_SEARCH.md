# Bidirectional bend-sequence search (experiment)

Status: experimental foundation; not enabled by FAST and not a manufacturing
approval mechanism.

## Why this branch exists

BendSeq currently has two distinct candidate-generation paths:

- fast_bfm_beam_search.py generates bounded, low-cost operation orders. Its
  output is explicitly unverified and is intended for candidate generation.
- sequence_search_2d.py explores complete bend orders with sampled 2D
  transition screening, optional setup scoring, progressive replay and
  resource limits. It does not perform native Stage C 3D validation.

They are not interchangeable search directions. The first is a bounded beam
search over staged operation masks; the second is a geometry-aware DFS over
folded bend subsets and setup variants. This experiment must preserve both
until a common state and transition contract has been proven.

## Search model

bidirectional_search.py provides a headless, directed bidirectional Dijkstra
coordinator. The caller supplies:

- a start state (flat part) and a goal state (fully folded part);
- a canonical state key;
- forward transition generation from the flat side;
- backward predecessor generation from the folded side;
- the original forward transition cost on both traversals.

The backward callback must return actual predecessor states. It must not
assume that every geometrically unfolded shape is a physically reversible
press-brake operation. Every reconstructed route must be replayed in the
normal flat-to-folded direction through the existing screening and validation
pipeline before it can be offered as a candidate.

## State identity is safety-critical

A key based only on the set of completed bend IDs is valid only if all other
state variables are deterministic functions of that set. If future
feasibility or cost depends on staged PREBEND/FINISH angles, loading
orientation, machine station, selected tooling, backgauge position, bend shift,
or another path-dependent choice, those values must be represented in the
key or kept as separate non-equivalent states.

Do not merge states merely because their displayed solids look alike.
Geometric equivalence is not necessarily process equivalence.

## Cost and pruning rules

- All transition costs must be finite and non-negative.
- Backward traversal uses the cost of the corresponding forward operation.
- Unknown geometry and incomplete screening are not evidence of clearance.
- Only a proven blocking result may hard-prune a transition.
- A budget-limited route is returned as non-optimal; the engine never labels
  it optimal merely because it found a route.
- The generic graph engine does not calculate geometric feasibility, collision
  risk, operator movement, tool changes or backgauge travel itself.

The existing OperationWeights / transition_penalty model can supply process
costs once the real adapter is connected. Cost components must remain
separately reportable so that an operator can understand why a route ranked
higher.

## Integration sequence

1. Keep the current FAST and 2D DFS paths unchanged.
2. Build an adapter that snapshots/restores FoldState and creates genuine
   forward and predecessor transitions using existing Stage A/B checks.
3. Include all process-relevant variables in the canonical state identity.
4. Join frontiers only on exact canonical state identity.
5. Replay every joined route from the flat state at full sampling density.
6. Send the replayed candidate through native 3D validation; retain unknown
   results as unverified, never as clear.
7. Compare candidate validity, best cost, explored states, geometry calls and
   elapsed time against the existing searchers on the same demo FCStd parts.
8. Enable the new search in FAST only after parity and regression acceptance.

## Initial tests

Run:

~~~sh
python -m unittest discover -s tests -p 'test_bidirectional_search.py' -v
python -m compileall -q freecad/bendseq/core/kinematics2d/bidirectional_search.py
~~~

The graph tests verify directed paths, minimum cost, exhausted frontiers,
resource-limit reporting, zero-cost transitions, and invalid costs. They do
not replace FreeCAD/OCCT integration tests or real-part acceptance.
