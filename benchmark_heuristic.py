"""Time the submitted A* and two benchmark-only versions of a fluid-aware heuristic.

Run python3 benchmark_heuristic.py --help from the homework directory.
"""
import argparse
from bisect import bisect_left
from collections import Counter
from statistics import mean
from time import perf_counter
import math
import multiprocessing
import sys

import ex1
from problems import comp_problems, non_comp_problems


class FluidTable:
    """Layer t stores improvements in minimum fluid needed to arrive within t turns."""

    def __init__(self, problem):
        self.problem = problem
        capacity = problem.max_web_fluid
        stationary = Counter(cycle[0] for cycle in problem.villain_cycles.values()
                             if len(set(cycle)) == 1)
        damage = {tile: count * problem.villain_damage for tile, count in stationary.items()}
        # Most tiles need just one ID. Extra IDs remember one recently used cache.
        self.free = {tile: i for i, tile in enumerate(problem.swing_costs)}
        self.variants = {}
        states = [(tile, None, 0) for tile in self.free]
        self.incoming = [[] for _ in states]
        self.refills = [[] for _ in states]

        def state_id(tile, origin, remaining):
            if remaining <= 0 or tile == problem.destination:
                return self.free[tile]
            if tile != origin:
                reach = problem.swing_range
                dr, dc = abs(tile[0] - origin[0]), abs(tile[1] - origin[1])
                earliest_return = (dr + reach - 1) // reach + (dc + reach - 1) // reach
                if earliest_return >= remaining:
                    return self.free[tile]
            cache_index = problem.web_caches[origin][0]
            timers = self.variants.setdefault(tile, {}).setdefault(cache_index, {})
            if remaining not in timers:
                timers[remaining] = len(states)
                states.append((tile, origin, remaining))
                self.incoming.append([])
                self.refills.append([])
            return timers[remaining]

        # New IDs appended during this loop are processed in turn.
        goals = []
        for source, (tile, origin, remaining) in enumerate(states):
            if tile == problem.destination:
                goals.append(source)
                continue
            for target, cost in problem.swing_costs[tile].items():
                required = cost + damage.get(target, 0)
                if required <= capacity:
                    dest = state_id(target, origin, remaining - 1)
                    self.incoming[dest].append((source, required))
            if remaining:
                dest = state_id(tile, origin, remaining - 1)
                self.incoming[dest].append((source, damage.get(tile, 0)))
            cache = problem.web_caches.get(tile)
            if cache and origin != tile:
                dest = state_id(tile, tile, cache[2])
                self.refills[dest].append((source, cache[1], damage.get(tile, 0)))

        self.front = dict.fromkeys(goals, 0)
        # Negative requirements increase, so binary search finds the first affordable layer.
        self.history = {goal: [(0, 0)] for goal in goals}
        self.depth = 0

    def advance(self):
        following = {}
        capacity = self.problem.max_web_fluid
        history = self.history

        def improve(tile, need):
            if need <= capacity and (tile not in history or need < -history[tile][-1][0]):
                if need < following.get(tile, math.inf):
                    following[tile] = need

        for tile, need in self.front.items():
            for source, cost in self.incoming[tile]:
                improve(source, need + cost)
            for source, amount, damage in self.refills[tile]:
                before_damage = need + damage
                if before_damage <= capacity:
                    improve(source, max(0, before_damage - amount))
        self.depth += 1
        for tile, need in following.items():
            history.setdefault(tile, []).append((-need, self.depth))
        self.front = following

    def h(self, node):
        tile, fluid, _, cooldowns, finished = node.state
        if finished:
            return 0
        best = self.distance(self.free[tile], fluid)
        for index, timers in self.variants.get(tile, {}).items():
            variant = timers.get(cooldowns[index])
            if variant is not None:
                best = max(best, self.distance(variant, fluid))
        return best

    def distance(self, state_id, fluid):
        while self.front and (state_id not in self.history or -self.history[state_id][-1][0] > fluid):
            self.advance()
        labels = self.history.get(state_id, ())
        index = bisect_left(labels, (-fluid,))
        if index == len(labels):
            return math.inf
        return labels[index][1] + 1


def large_game(base):
    """Join five competitive maps west to east through four single-tile crossings."""
    board = base["map"]
    rows, cols = len(board), len(board[0])
    city = [[] for _ in board]
    heights = [[] for _ in board]
    villains, caches = {}, []
    for copy in range(5):
        def place(tile):
            row, col = tile
            return (rows - 1 - row if copy % 2 else row, copy * (cols + 1) + col)

        for row in range(rows):
            source = rows - 1 - row if copy % 2 else row
            city[row].extend("P" if tile == "D" else tile for tile in board[source])
            heights[row].extend(base["heights"][source])
            if copy < 4:
                crossing = place((rows - 1, cols - 1))[0] == row
                city[row].append("P" if crossing else "I")
                heights[row].append(base["heights"][source][-1])
        for name, route in base["villains"].items():
            villains[f"{copy}-{name}"] = [place(tile) for tile in route]
        for cache in base["web_caches"]:
            caches.append(dict(cache, location=place(cache["location"])))
        if copy < 4:
            caches.append(dict(location=place((rows - 1, cols - 1)),
                               refill_amount=base["spiderman"]["max_web_fluid"], cooldown=1))
    city[-1][-1] = "D"
    return dict(map=city, heights=heights, villains=villains, web_caches=caches,
                spiderman=dict(base["spiderman"]))


def mixed_large_game(blocks):
    """Join a sequence of competitive maps west to east into one rectangular city."""
    height = max(len(base["map"]) for base in blocks)
    city = [[] for _ in range(height)]
    heights = [[] for _ in range(height)]
    villains, caches = {}, []
    max_fluid = max(base["spiderman"]["max_web_fluid"] for base in blocks)
    villain_damage = max(base["spiderman"]["villain_damage"] for base in blocks)
    col_offset = 0

    for copy, base in enumerate(blocks):
        board = base["map"]
        rows, cols = len(board), len(board[0])
        flip = bool(copy % 2)

        def place(tile, rows=rows, flip=flip, col_offset=col_offset):
            row, col = tile
            return (rows - 1 - row if flip else row, col_offset + col)

        for row in range(height):
            if row < rows:
                source = rows - 1 - row if flip else row
                city[row].extend("P" if tile == "D" else tile for tile in board[source])
                heights[row].extend(base["heights"][source])
            else:
                city[row].extend(["I"] * cols)
                heights[row].extend([0] * cols)

        for name, route in base["villains"].items():
            villains[f"{copy}-{name}"] = [place(tile) for tile in route]
        for cache in base["web_caches"]:
            caches.append(dict(cache, location=place(cache["location"])))

        exit_tile = place((rows - 1, cols - 1))
        col_offset += cols

        if copy < len(blocks) - 1:
            caches.append(dict(location=exit_tile, refill_amount=max_fluid, cooldown=1))
            next_rows = len(blocks[copy + 1]["map"])
            next_entry_row = next_rows - 1 if (copy + 1) % 2 else 0
            lo, hi = sorted((exit_tile[0], next_entry_row))
            for row in range(height):
                city[row].append("P" if lo <= row <= hi else "I")
                heights[row].append(0)
            if lo < hi:
                caches.append(dict(location=(next_entry_row, col_offset),
                                   refill_amount=max_fluid, cooldown=1))
            col_offset += 1
        else:
            city[exit_tile[0]][exit_tile[1]] = "D"

    spiderman = dict(
        blocks[0]["spiderman"],
        max_web_fluid=max_fluid,
        villain_damage=villain_damage,
    )
    return dict(map=city, heights=heights, villains=villains, web_caches=caches,
                spiderman=spiderman)


MIXED_LARGE_SPECS = (
    ("L5", (0, 1, 0, 1)),          # C1-C2-C1-C2 (30x113)
    ("L6", (1, 2, 1, 0)),          # C2-C3-C2-C1 (40x128)
    ("L7", (0, 1, 2, 3)),          # C1-C2-C3-C4 (50x148)
    ("L8", (3, 2, 1, 0)),          # C4-C3-C2-C1 (50x148)
    ("L9", (2, 3, 2, 3)),          # C3-C4-C3-C4 (50x183)
    ("L10", (3, 1, 2, 3, 0)),      # C4-C2-C3-C4-C1 (50x199)
)


def games(suite):
    if suite in ("regular", "all"):
        yield from ((f"N{i}", game) for i, game in enumerate(non_comp_problems, 1))
    if suite in ("competitive", "all"):
        yield from ((f"C{i}", game) for i, game in enumerate(comp_problems, 1))
    if suite in ("large", "all"):
        yield from ((f"L{i}", large_game(game)) for i, game in enumerate(comp_problems, 1))
        yield from ((name, mixed_large_game([comp_problems[i] for i in indices]))
                    for name, indices in MIXED_LARGE_SPECS)


def run_game(game, mode, connection, memory_mib):
    try:
        if memory_mib:
            import resource
            limit = memory_mib * 1024**2
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        connection.send("ready")
        start = perf_counter()
        problem = ex1.create_spiderman_problem(game)
        built = perf_counter()
        heuristic = problem.h
        if mode in ("eager", "lazy"):
            table = FluidTable(problem)
            if mode == "eager":
                while table.front:
                    table.advance()
            heuristic = table.h
        prepared = perf_counter()
        solution = ex1.astar_search(problem, heuristic)
        end = perf_counter()
        actions = solution.solution() if solution is not None else None
        connection.send(("ok", solution.path_cost if solution else "none",
                         built - start, prepared - built, end - prepared, end - start, actions))
    except MemoryError:
        connection.send(("memory",))
    except Exception as exc:
        connection.send(("error", repr(exc)))
    finally:
        connection.close()


def timed(game, mode, timeout, memory_mib):
    context = multiprocessing.get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    process = context.Process(target=run_game, args=(game, mode, writer, memory_mib))
    process.start()
    writer.close()
    try:
        if not reader.poll(timeout):
            return ("startup timeout",)
        ready = reader.recv()
        if ready != "ready":
            return ready
        if not reader.poll(timeout):
            return ("timeout",)
        result = reader.recv()
        if result[0] == "ok" and result[5] > timeout:
            return ("timeout",)
        if result[0] == "ok" and result[6] is not None:
            # Replay after the watchdog has received the result, outside the grading budget.
            problem = ex1.create_spiderman_problem(game)
            state = problem.initial
            for action in result[6]:
                if action not in problem.actions(state):
                    raise ValueError(f"illegal solution step {action}")
                state = problem.result(state, action)
            if len(result[6]) != result[1] or not problem.goal_test(state):
                raise ValueError("invalid solution length or missing finish")
        return result
    except EOFError:
        return ("worker exited",)
    finally:
        if process.is_alive():
            process.kill()
        process.join()
        reader.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("regular", "competitive", "large", "all"), default="large")
    parser.add_argument("--cases", nargs="+", help="optional game IDs, e.g. L1 L4")
    parser.add_argument("--modes", nargs="+", choices=("current", "eager", "lazy"),
                        default=["eager", "lazy"])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=60, help="wall seconds per trial, at most 60")
    parser.add_argument("--memory-mib", type=int, default=1024 if sys.platform.startswith("linux") else 0,
                        help="per-worker address-space limit on Unix, 0 disables")
    args = parser.parse_args()
    if args.repeat < 1 or not 0 < args.timeout <= 60 or args.memory_mib < 0:
        parser.error("require positive repeats, a timeout in (0, 60], and nonnegative memory")
    cases = dict(games(args.suite))
    if args.cases and set(args.cases) - cases.keys():
        parser.error("unknown case for selected suite")
    print("game  grid      mode     ok/runs  turns    base_ms   extra_ms   search_ms   total_ms    max_ms  failures", flush=True)
    for name in args.cases or cases:
        game = cases[name]
        expected = set()
        for mode in args.modes:
            results = [timed(game, mode, args.timeout, args.memory_mib) for _ in range(args.repeat)]
            good = [r for r in results if r[0] == "ok"]
            expected.update(r[1] for r in good)
            failures = Counter(" ".join(map(str, r)) for r in results if r[0] != "ok")
            times = [f"{1000 * mean(r[k] for r in good):10.3f}" for k in range(2, 6)] if good else ["         -"] * 4
            worst = f"{max(r[5] for r in good)*1000:9.3f}" if good else "        -"
            size = f"{len(game['map'])}x{len(game['map'][0])}"
            print(f"{name:5} {size:9} {mode:8} {len(good)}/{args.repeat:<5} "
                  f"{str(good[0][1]) if good else '-':5}", *times, worst, dict(failures), flush=True)
            if len(expected) > 1:
                raise RuntimeError(f"{name}: algorithms disagree on optimal length: {expected}")


if __name__ == "__main__":
    main()
