# Fluid-aware Spider-Man heuristic implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give A* a tighter lower bound on the number of turns to finish, with construction and search together under 60 seconds per tested game.

**Architecture:** Solve an easier version of the game backwards once per map. Store how much fluid is needed to arrive within each useful turn count. During A*, look up the earliest arrival affordable from the current state and add the finish turn.

**Tech stack:** Python 3.10 standard library. The local timings below used CPython 3.14.10.

**Spec:** [Homework 1 – Deterministic Search, pp. 1–5](<../../../Homework 1 – Deterministic Search Spider-Man Swings Through the City.pdf>). [Benchmark prototype](../../../benchmark_heuristic.py). [Current solver](../../../ex1.py).

## Global constraints

- Minimize turns. Every swing, wait, refill and finish takes one turn. Return a goal node for a solution or `None` for a proven unsolvable problem.
- “Your code must finish each problem within 60 seconds.” The grader times the constructor and A* together. A timeout is a separate outcome from unsolvability.
- “Use only Python 3.10 and the standard library” and “Only ex1.py is submitted.” Keep the benchmark and plan local. Preserve the public interfaces and hashable game state.

## Review focus

1. Passing over a high roof or a villain, and landing with exactly zero fluid.
2. Overlapping villains on a cache, tank saturation, and damage after refilling.
3. An active cooldown at lookup, multiple cooling caches, and a cache cooling for more than five turns.
4. Arrival versus finish, and states from which even the easier game is impossible.
5. A partial precomputation reaching its resource budget while a real solution still exists.

---

## What the estimate knows

| Game feature | Treatment in the heuristic |
|---|---|
| Geometry and heights | Reuse every legal straight swing from `swing_costs`. A swing of length `k` takes one turn and spends `k + max(0, landing_height − starting_height)` fluid. Intermediate walls block it. Intermediate heights and villains have no effect. |
| Current fuel | Start each lookup with the fluid in the A* node. Charge every swing along the relaxed route, keep the tank within capacity and allow arrival with zero. |
| Caches | Require a visit to an actual cache and one turn per refill. Apply that cache's actual refill amount, capped at tank capacity, before damage. A route may use several caches or return to one. |
| Cooldowns and waits | After each refill, track that cache for up to five turns. A second refill there must wait until the tracked timer expires. Swings and waits advance the timer. Taking a refill elsewhere replaces the remembered cache. At lookup, try each applicable active timer from the real state independently and take the **maximum** of the resulting lower bounds. Five covers the supplied competitive games and bounds the number of timer states on other inputs. |
| Villains | For each tile, count villains whose entire route stays there. Charge their combined damage after every swing, refill or wait ending there. Moving villains are free in the estimate. The actual search checks every villain at the real patrol phase. |
| Goal | An unfinished node on the destination costs one remaining turn. A finished node costs zero. Return infinity only when the completed table proves that even the easier game cannot finish. |

**Example from supplied game N12.** At the start tile `(1, 1)`, with all caches ready, the current heuristic gives 4 turns. The new estimate is **13** with the supplied 3 fluid, **5** with 8 fluid and **4** with 12 fluid. Extra fluid changes which routes and refills are affordable. The actual optimum from the supplied start is 13.

**Why admissible.** Take any legal solution from a real state. Follow its actions in the easier game. The easier game charges the same swing costs, gives the same refills and can only reduce villain damage. Starting with at least as much fluid remains an advantage even when refills hit the tank cap. Forgetting a timer or shortening it can only make a refill available earlier. Each retained initial timer is a real restriction. The minimum remaining turns under any one of those relaxations is therefore at most the real optimum, and so is their maximum. A wait with no tracked timer can be omitted because it cannot improve the relaxed state. Every relaxed route also obeys the geometry of the current heuristic, so the complete table is at least as informative as the current bound. No independent estimates are added together except for the mandatory finish action.

## Data to build before search

1. Build a table of unavoidable, stationary damage by tile.
2. Assign an integer ID to each tile with all caches ready. Add IDs for reachable combinations of tile, one remembered cache and its remaining timer. Drop a timer when even the fastest geometric return would take as many turns as it has left. That lower bound is the row difference divided by swing range and rounded up, plus the column difference treated the same way.
3. Build incoming swing, wait and refill edges for those IDs. Retain each swing's fluid cost and landing damage. For a refill retain its amount and damage separately because the tank cap applies between them.
4. Start at every destination ID with zero required fluid and zero travel turns. Work backwards one action at a time. If the successor requires `q` fluid, a swing or wait predecessor needs `q + action_cost + damage`. For a refill it needs `max(0, q + damage − refill_amount)`, provided `q + damage <= capacity`. Discard requirements exceeding capacity.
5. Record a new pair of turns and required fluid only when the required fluid strictly decreases. Continue until a whole layer produces no improvement. For a given ID, binary search those pairs for the first affordable turn count. Missing entries in an exhausted table mean unreachable. The same table serves all A* nodes in this game.

There is no table over all patrol phases or all cooldown combinations. For capacity `C` and `S` abstract IDs, there are at most `S × (C + 1)` retained pairs, often far fewer. An abstract edge can be revisited at most `C + 1` times as its target's requirement improves. A lookup costs a binary search per matching timer, plus a scan of the variants local to that tile.

## Implementation tasks

### Task 1 — Port the measured table

**Files:** Modify `ex1.py` around lines 93 and 155; create local-only `test_fluid_heuristic.py`. Reference `benchmark_heuristic.py:18`.

**Interfaces:** `_FluidTable(problem: SpiderManProblem)`, `advance(self) -> None`, `h(self, node: search.Node) -> float`. Preserve `SpiderManProblem.h(self, node)` and `astar_search(problem, heuristic)`.

- [ ] Add `test_n12_fluid_changes_turns` using the supplied map. Assert estimates of 13, 5 and 4 for 3, 8 and 12 fluid at its start. Assert 1 on the unfinished destination and 0 after finish.
- [ ] Run `python3 -m unittest test_fluid_heuristic`. Expect the start-with-3 assertion to fail on the current heuristic.
- [ ] Port the benchmark's sparse table into `ex1.py`. Construct it after the caches, patrols and destination are available. Exhaust its layers in the constructor and delegate heuristic lookups to it. Keep the existing terrain distance available for Task 2.
- [ ] Add `test_real_state_bounds` on all 12 regular games. Enumerate the reachable states with the real transitions and calculate exact remaining turns backwards from all reachable finished states. For every state assert `terrain_bound <= h <= exact_remaining`, using infinity for unreachable goals.
- [ ] Cover overlapping stationary villains on a real cache, exactly-zero landings, passing over a high tile, and overlapping cooldowns including one greater than five by varying individual fields of supplied maps in the local unit tests. Compare the estimate with an exact search of real transitions. For the refill boundary explicitly assert that `q + damage == capacity` is possible and `q + damage > capacity` is impossible via that refill.
- [ ] Run the unit suite and the regular benchmark. Expect the exhaustive inequalities to hold, all returned plans to replay legally, and N2 to return no solution.
- [ ] If committing, stage only the reviewed heuristic change and its local tests. Keep pre-existing edits in the working tree separate.

### Task 2 — Bound setup on unfamiliar inputs and verify the submission path

**Files:** Modify `ex1.py` and extend `test_fluid_heuristic.py`. Run the existing `check.py` and `benchmark_heuristic.py`.

**Interfaces:** `_try_build_fluid_table(problem: SpiderManProblem, deadline: float) -> _FluidTable | None`. A missing table selects the existing terrain heuristic. These protective limits are proposed for deployment; the timings below measure the full prototype.

- [ ] Add `test_interrupted_setup_uses_terrain`. Force a deadline in the past and a budget crossing during propagation on supplied N12. Assert the fallback gives 4 at the start and A* returns 13 turns. Run the test before integration and confirm failure.
- [ ] Give optional table construction two wall-clock seconds from the start of the problem constructor. Skip the attempt if the deadline has already passed. Check time during graph construction and layer expansion, at least every 256 edge operations. Stop at one million stored edges or 500,000 stored labels as additional memory limits. Drop any partial table and use the terrain bound for that game. Never use an incomplete table to claim unsolvability.
- [ ] Run `python3 -m unittest test_fluid_heuristic` and `python3 check.py` under Python 3.10. Confirm all exact-distance checks and regular results, including the no-solution case.
- [ ] Run `python3 benchmark_heuristic.py --suite all --modes current eager --repeat 5` on a grading machine. After integration, `current` measures the submitted implementation. Require zero timeouts, memory failures, illegal plans or length discrepancies, and every constructor-plus-search trial below 60 seconds. Retest fallback correctness if the budget is changed.
- [ ] If committing, stage only the reviewed budget and test changes. Submit only `ex1.py`.

## Measurements and reproduction

Five cold-process trials per game and candidate mode, 12 regular games, four supplied competitive games and four enlarged games. Each uses the same submitted A* and real transition rules. **Eager** builds all layers before search. **Lazy** builds the same incoming graph before search and grows a shared table during lookups; later lookups reuse completed layers. Base is the original constructor including its terrain table. Extra is the candidate's additional setup. Table values are means in milliseconds, including the cost of both tables in the eager total. Game generation, interpreter startup and plan replay are outside the reported time.

| Game | Grid | Turns | Base setup | Extra eager setup | Eager search | Eager total | Lazy total |
|---|---|---:|---:|---:|---:|---:|---:|
| N12 | 7x6 | 13 | 0.265 | 0.475 | 0.694 | 1.433 | 1.428 |
| C1 | 25x25 | 16 | 8.289 | 6.523 | 2.469 | 17.281 | 17.355 |
| C2 | 30x30 | 18 | 13.774 | 17.600 | 8.036 | 39.410 | 38.535 |
| C3 | 40x40 | 18 | 24.920 | 32.815 | 6.311 | 64.045 | 62.978 |
| C4 | 50x50 | 40 | 26.272 | 44.621 | 36.389 | 107.282 | 112.071 |
| L1 | 25x129 | 76 | 30.747 | 35.597 | 17.047 | 83.391 | 82.532 |
| L2 | 30x154 | 88 | 58.972 | 96.837 | 73.467 | 229.276 | 229.982 |
| L3 | 40x204 | 90 | 123.718 | 216.611 | 54.806 | 395.136 | 372.683 |
| L4 | 50x254 | 184 | 126.263 | 245.501 | 228.360 | 600.124 | 602.206 |

**Decision.** Reuse one table per game. Eager and lazy totals are close, and lazy was faster on L3. The timings support reuse and show that a full build fits on these maps. They do not establish that upfront computation is always faster. Prefer eager for implementation because A* lookups are then read-only and it is simple to discard a build that exceeds its budget.

**Baseline.** With the original heuristic, a separate single trial took 35.628 s on C4 and 45.482 s on L1. Both returned the same turn counts as the prototype. The original solver timed out on L2 and L4. On L3 its worker exited without returning a result; the cause was not established. On C4, the original start estimate was 27, a preliminary fluid-only relaxation gave 32, and remembering one cache raised it to 38 against the actual optimum of 40.

**Checks.** All 200 candidate trials finished. The slowest eager trial took 0.6094 s rounded up, and the slowest lazy trial took 0.6108 s rounded up. N2 was unsolvable in both modes. The runner replays each returned plan against the real game rules. An independent traversal of the real state graph on all 12 regular games checked every one of 23,264 reachable states against its exact remaining distance. The candidate always lay between the current bound and the exact distance, including unreachable states. These measurements characterize this machine and these inputs. The PDF gives no upper bound on hidden map size, tank capacity or patrol period, so no universal 60-second guarantee follows.

**Larger workload.** L1–L4 use the four supplied competitive maps. Join five copies of each west to east, mirror alternate copies vertically and use one passable crossing per separator wall. Copy their heights, villains and caches; put an extra refill cache before each crossing. Start at the original first tile and finish at the far end of the fifth copy. The rectangles contain 5.08–5.16 times the original tile counts. These are long multi-district routes with repeated patrol periods, not a prediction of the hidden maps' difficulty.

1. Run the enlarged comparison with `python3 benchmark_heuristic.py --suite large --modes eager lazy --repeat 5`.
2. Include the original solver with `python3 benchmark_heuristic.py --suite large --modes current eager lazy --repeat 1`.
3. Reproduce the full candidate run with `python3 benchmark_heuristic.py --suite all --modes eager lazy --repeat 5`.

The runner starts a fresh worker per trial and stops it at the wall-time limit. Linux workers also have a configurable 1,024 MiB address-space cap for local benchmarking. Timeout, worker failure and a completed search returning no solution are reported separately.
