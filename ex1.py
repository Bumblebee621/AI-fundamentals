import search
import math
import itertools
import heapq
from bisect import bisect_left
from collections import deque
from time import perf_counter


ids = ["212268379", "211579644"]


class SpiderManProblem(search.Problem):
    """This class implements the Spider-Man web-swinging problem according to the
    problem description file."""

    def __init__(self, initial):
        """Build the static city data and the initial search state."""
        setup_deadline = perf_counter() + 2.0
        city_map = initial["map"]
        heights = initial["heights"]
        spiderman = initial["spiderman"]
        swing_range = spiderman["swing_range"]
        self.swing_range = swing_range
        self.max_web_fluid = spiderman["max_web_fluid"]
        self.villain_damage = spiderman["villain_damage"]

        # The reachable swing destinations and their costs depend only on the map.
        rows = len(city_map)
        columns = len(city_map[0])
        last_row = rows - 1
        last_col = columns - 1
        # Share each coordinate across all swings that land on the same tile.
        locations = [
            [(r, c) if tile != "I" else None for c, tile in enumerate(tiles)]
            for r, tiles in enumerate(city_map)
        ]
        swing_costs = {}
        for row, tiles in enumerate(city_map):
            row_heights = heights[row]
            row_locations = locations[row]
            up_limit = swing_range if row >= swing_range else row
            down_limit = swing_range if last_row - row >= swing_range else last_row - row
            for column, tile in enumerate(tiles):
                if tile == "I":
                    continue
                location = row_locations[column]
                if tile == "D":
                    self.destination = location

                h0 = row_heights[column]
                costs = {}
                for distance in range(1, up_limit + 1):
                    tr = row - distance
                    target = locations[tr][column]
                    if target is None:
                        break
                    h1 = heights[tr][column]
                    costs[target] = distance + (h1 - h0) if h1 > h0 else distance
                for distance in range(1, down_limit + 1):
                    tr = row + distance
                    target = locations[tr][column]
                    if target is None:
                        break
                    h1 = heights[tr][column]
                    costs[target] = distance + (h1 - h0) if h1 > h0 else distance
                left_limit = swing_range if column >= swing_range else column
                for distance in range(1, left_limit + 1):
                    tc = column - distance
                    target = row_locations[tc]
                    if target is None:
                        break
                    h1 = row_heights[tc]
                    costs[target] = distance + (h1 - h0) if h1 > h0 else distance
                right_limit = swing_range if last_col - column >= swing_range else last_col - column
                for distance in range(1, right_limit + 1):
                    tc = column + distance
                    target = row_locations[tc]
                    if target is None:
                        break
                    h1 = row_heights[tc]
                    costs[target] = distance + (h1 - h0) if h1 > h0 else distance
                swing_costs[location] = costs
        self.swing_costs = swing_costs

        self._min_swings_to_goal = None

        self.villain_cycles: dict[str, tuple[tuple[int, int], ...]] = {}
        for name, patrol in initial["villains"].items():
            path = tuple(tuple(location) for location in patrol)
            # Walk back along the same path without repeating the endpoints.
            self.villain_cycles[name] = path + path[-2:0:-1]
        self.patrol_period = math.lcm(*(len(cycle) for cycle in self.villain_cycles.values()))
        self._villain_damage_by_phase: dict[int, dict[tuple[int, int], int]] = {}

        self.web_caches = {
            tuple(cache["location"]): (index, cache["refill_amount"], cache["cooldown"])
            for index, cache in enumerate(initial["web_caches"])
        }

        # State fields: location, web fluid, patrol phase, cache cooldowns, finished.
        initial_state = (
            tuple(spiderman["starting_location"]),
            spiderman["starting_web_fluid"],
            0,
            (0,) * len(self.web_caches),
            False,
        )
        super().__init__(initial_state)
        self._table_tier = 1
        try:
            self._fluid_table = _FluidTable(self, setup_deadline, track_cooldowns=True)
        except _TableBudgetReached:
            self._fallback_to_tier2()

    def _fallback_to_tier2(self):
        """Fall back from full cooldown table to 0-timer fluid table, or terrain BFS."""
        if self._table_tier >= 2:
            self._table_tier = 3
            self._fluid_table = None
            return
        self._table_tier = 2
        try:
            self._fluid_table = _FluidTable(self, perf_counter() + 1.0, track_cooldowns=False)
        except _TableBudgetReached:
            self._table_tier = 3
            self._fluid_table = None

    @property
    def min_swings_to_goal(self):
        """Lazily compute backward BFS swing distances only if needed as fallback."""
        if self._min_swings_to_goal is None:
            reverse_swings = {location: [] for location in self.swing_costs}
            for source, targets in self.swing_costs.items():
                for target, cost in targets.items():
                    if cost <= self.max_web_fluid:
                        reverse_swings[target].append(source)
            distances = {self.destination: 0}
            frontier = deque([self.destination])
            while frontier:
                target = frontier.popleft()
                next_swings = distances[target] + 1
                for source in reverse_swings[target]:
                    if source not in distances:
                        distances[source] = next_swings
                        frontier.append(source)
            self._min_swings_to_goal = distances
        return self._min_swings_to_goal

    def _villain_damage_at_phase(self, phase: int) -> dict[tuple[int, int], int]:
        """Lazily cache total villain damage per tile for a given patrol phase."""
        damage_map = self._villain_damage_by_phase.get(phase)
        if damage_map is None:
            damage_map = {}
            dmg = self.villain_damage
            for cycle in self.villain_cycles.values():
                tile = cycle[phase % len(cycle)]
                damage_map[tile] = damage_map.get(tile, 0) + dmg
            self._villain_damage_by_phase[phase] = damage_map
        return damage_map

    def actions(self, state: tuple[tuple[int, int], int, int, tuple[int, ...], bool]) -> list[tuple]:
        """Return the valid actions that can be executed in the given state."""
        location, _, _, cooldowns, finished = state
        if finished:
            return []

        candidates = [("swing", target) for target in self.swing_costs[location]]
        candidates.append(("wait",))
        cache = self.web_caches.get(location)
        if cache is not None and cooldowns[cache[0]] == 0:
            candidates.append(("refill",))
        if location == self.destination:
            candidates.append(("finish",))

        return [action for action in candidates if self.result(state, action) is not None]

    def result(self, state, action):
        """Apply a candidate action, returning None if the fluid would go below zero."""
        location, fluid, patrol_phase, cooldowns, _ = state
        action_name = action[0]
        if action_name == "finish":
            return (location, fluid, patrol_phase, cooldowns, True)

        next_cooldowns = [max(0, remaining - 1) for remaining in cooldowns]
        if action_name == "swing":
            target = action[1]
            fluid -= self.swing_costs[location][target]
            location = target
        elif action_name == "refill":
            index, amount, cooldown = self.web_caches[location]
            fluid = min(self.max_web_fluid, fluid + amount)
            next_cooldowns[index] = cooldown

        next_phase = (patrol_phase + 1) % self.patrol_period
        fluid -= self._villain_damage_at_phase(next_phase).get(location, 0)

        if fluid < 0:
            return None
        return (location, fluid, next_phase, tuple(next_cooldowns), False)

    def _search_successors(self, state):
        """Yield non-dominated legal (action, next_state) pairs in a single pass for A*."""
        location, fluid, patrol_phase, cooldowns, finished = state
        if finished:
            return
        if location == self.destination:
            yield (("finish",), (location, fluid, patrol_phase, cooldowns, True))
            return

        next_phase = (patrol_phase + 1) % self.patrol_period
        damage_at_next = self._villain_damage_at_phase(next_phase)
        has_cooldown = any(cooldowns)
        if has_cooldown:
            dec_cooldowns = tuple(remaining - 1 if remaining > 0 else 0 for remaining in cooldowns)
        else:
            dec_cooldowns = cooldowns

        for target, cost in self.swing_costs[location].items():
            next_fluid = fluid - cost - damage_at_next.get(target, 0)
            if next_fluid >= 0:
                yield (("swing", target), (target, next_fluid, next_phase, dec_cooldowns, False))

        location_damage = damage_at_next.get(location, 0)
        if self.patrol_period > 1 or has_cooldown:
            wait_fluid = fluid - location_damage
            if wait_fluid >= 0:
                yield (("wait",), (location, wait_fluid, next_phase, dec_cooldowns, False))

        if fluid < self.max_web_fluid:
            cache = self.web_caches.get(location)
            if cache is not None and cooldowns[cache[0]] == 0:
                index, amount, cooldown = cache
                refill_fluid = min(self.max_web_fluid, fluid + amount) - location_damage
                if refill_fluid >= 0:
                    refill_cooldowns = dec_cooldowns[:index] + (cooldown,) + dec_cooldowns[index + 1:]
                    yield (("refill",), (location, refill_fluid, next_phase, refill_cooldowns, False))

    def goal_test(self, state):
        """Return True once Spider-Man has executed the finish action."""
        return state[-1]

    def h(self, node):
        """Estimate turns to finish from this location with the available web fluid."""
        location, fluid, _, cooldowns, finished = node.state
        if finished:
            return 0
        while self._fluid_table is not None:
            try:
                return self._fluid_table.travel_turns(location, fluid, cooldowns) + 1
            except _TableBudgetReached:
                self._fallback_to_tier2()
        return self.min_swings_to_goal.get(location, math.inf) + 1


class _TableBudgetReached(Exception):
    """Use the terrain estimate when the optional fluid table exceeds its budget."""


class _FluidTable:
    """Minimum fluid needed to arrive within each turn count, remembering one cache."""

    def __init__(self, problem, deadline, track_cooldowns=True):
        self.free = {}
        self.variants = {}
        self._incoming, self._refills = self._reverse_edges(problem, deadline, track_cooldowns)
        num_states = len(self._incoming)
        goal = self.free[problem.destination]
        capacity = problem.max_web_fluid
        self._capacity = capacity
        self._best_needed = [capacity + 1] * num_states
        self._best_needed[goal] = 0
        self.labels = [[] for _ in range(num_states)]
        self.labels[goal].append((0, 0))
        self._layer = {goal: 0}
        self._label_count = 1
        self._turns = 0
        self._budget_remaining = deadline - perf_counter()
        if self._budget_remaining <= 0:
            raise _TableBudgetReached

    @staticmethod
    def _check_time(deadline):
        if perf_counter() >= deadline:
            raise _TableBudgetReached

    def _reverse_edges(self, problem, deadline, track_cooldowns=True):
        self._check_time(deadline)
        damage = {}
        villain_dmg = problem.villain_damage
        for cycle in problem.villain_cycles.values():
            tile = cycle[0]
            if all(position == tile for position in cycle):
                damage[tile] = damage.get(tile, 0) + villain_dmg

        swing_costs = problem.swing_costs
        capacity = problem.max_web_fluid
        web_caches = problem.web_caches
        destination = problem.destination
        free = self.free

        tiles = list(swing_costs)
        num_tiles = len(tiles)
        for idx, tile in enumerate(tiles):
            free[tile] = idx
        dest_id = free[destination]

        incoming = [[] for _ in range(num_tiles)]
        refills = [None] * num_tiles
        edge_count = 0

        if not track_cooldowns:
            # 0-timer fluid-only relaxation: one state per tile, no cooldown variants.
            for tile_id, tile in enumerate(tiles):
                if not (tile_id & 4095) and perf_counter() >= deadline:
                    raise _TableBudgetReached
                if tile_id == dest_id:
                    continue
                for target, cost in swing_costs[tile].items():
                    spend = cost + damage.get(target, 0)
                    if spend <= capacity:
                        incoming[free[target]].append((tile_id, spend))
                        edge_count += 1
                cache = web_caches.get(tile)
                if cache is not None:
                    dmg = damage.get(tile, 0)
                    bucket = refills[tile_id]
                    if bucket is None:
                        refills[tile_id] = [(tile_id, dmg, cache[1])]
                    else:
                        bucket.append((tile_id, dmg, cache[1]))
                    edge_count += 1
                if edge_count >= 1_000_000:
                    raise _TableBudgetReached
            return incoming, refills

        variants = self.variants
        reach = problem.swing_range
        timer_states = []

        def get_variant(target_id, target, cache_tile_id, cache_r, cache_c, cache_index, rem):
            by_tile = variants.get(target)
            if by_tile is None:
                timers = {}
                variants[target] = {cache_index: timers}
            else:
                timers = by_tile.get(cache_index)
                if timers is None:
                    timers = {}
                    by_tile[cache_index] = timers
                else:
                    sid = timers.get(rem)
                    if sid is not None:
                        return sid
            sid = len(incoming)
            timers[rem] = sid
            timer_states.append((sid, target_id, target, cache_tile_id, cache_r, cache_c, cache_index, rem))
            incoming.append([])
            refills.append(None)
            return sid

        # Pass 1: emit all free-state swing edges without precomputing swings for non-cache tiles.
        if damage:
            damage_get = damage.get
            for tile_id, tile in enumerate(tiles):
                if not (tile_id & 4095) and perf_counter() >= deadline:
                    raise _TableBudgetReached
                if tile_id == dest_id:
                    continue
                for target, cost in swing_costs[tile].items():
                    spend = cost + damage_get(target, 0)
                    if spend <= capacity:
                        incoming[free[target]].append((tile_id, spend))
                        edge_count += 1
                if edge_count >= 1_000_000:
                    raise _TableBudgetReached
        else:
            for tile_id, tile in enumerate(tiles):
                if not (tile_id & 4095) and perf_counter() >= deadline:
                    raise _TableBudgetReached
                if tile_id == dest_id:
                    continue
                for target, cost in swing_costs[tile].items():
                    if cost <= capacity:
                        incoming[free[target]].append((tile_id, cost))
                        edge_count += 1
                if edge_count >= 1_000_000:
                    raise _TableBudgetReached

        # Emit free-state refill edges and seed Pass 2 cooldown states directly from web_caches.
        for tile, (cache_index, amount, cooldown) in web_caches.items():
            tile_id = free.get(tile)
            if tile_id is None or tile_id == dest_id:
                continue
            dmg = damage.get(tile, 0) if damage else 0
            if cooldown > 0:
                dest = get_variant(tile_id, tile, tile_id, tile[0], tile[1], cache_index, cooldown)
            else:
                dest = tile_id
            bucket = refills[dest]
            if bucket is None:
                refills[dest] = [(tile_id, dmg, amount)]
            else:
                bucket.append((tile_id, dmg, amount))
            edge_count += 1
        if edge_count >= 1_000_000:
            raise _TableBudgetReached

        # Pass 2: expand discovered cooldown timer states (caching swings lazily per tile).
        cached_swings = {}
        for idx, (sid, tile_id, tile, cache_tile_id, cache_r, cache_c, cache_index, remaining) in enumerate(timer_states):
            if not (idx & 4095) and perf_counter() >= deadline:
                raise _TableBudgetReached
            swings = cached_swings.get(tile_id)
            if swings is None:
                if damage:
                    swings = []
                    for target, cost in swing_costs[tile].items():
                        spend = cost + damage.get(target, 0)
                        if spend <= capacity:
                            swings.append((free[target], target, spend))
                else:
                    swings = [
                        (free[target], target, cost)
                        for target, cost in swing_costs[tile].items()
                        if cost <= capacity
                    ]
                cached_swings[tile_id] = swings
            dmg = damage.get(tile, 0) if damage else 0
            if remaining == 1:
                for target_id, _, spend in swings:
                    incoming[target_id].append((sid, spend))
                incoming[tile_id].append((sid, dmg))
            elif remaining == 2:
                # With next_rem == 1, only the cache tile itself keeps its cooldown timer.
                for target_id, target, spend in swings:
                    if target_id == cache_tile_id:
                        dest = get_variant(target_id, target, cache_tile_id, cache_r, cache_c, cache_index, 1)
                    else:
                        dest = target_id
                    incoming[dest].append((sid, spend))
                wait_dest = (
                    get_variant(tile_id, tile, cache_tile_id, cache_r, cache_c, cache_index, 1)
                    if tile_id == cache_tile_id
                    else tile_id
                )
                incoming[wait_dest].append((sid, dmg))
            else:
                next_rem = remaining - 1
                # With next_rem >= 2, keep timer on cache_tile or any tile within 1 return swing.
                for target_id, target, spend in swings:
                    if target_id == dest_id:
                        dest = target_id
                    elif target_id == cache_tile_id:
                        dest = get_variant(target_id, target, cache_tile_id, cache_r, cache_c, cache_index, next_rem)
                    else:
                        tr, tc = target
                        if (
                            (tr == cache_r and -reach <= tc - cache_c <= reach)
                            or (tc == cache_c and -reach <= tr - cache_r <= reach)
                        ):
                            dest = get_variant(target_id, target, cache_tile_id, cache_r, cache_c, cache_index, next_rem)
                        else:
                            dest = target_id
                    incoming[dest].append((sid, spend))

                # Every tile in timer_states is already within 1 return swing of cache_tile.
                wait_dest = get_variant(tile_id, tile, cache_tile_id, cache_r, cache_c, cache_index, next_rem)
                incoming[wait_dest].append((sid, dmg))

            edge_count += len(swings) + 1
            cache = web_caches.get(tile)
            if cache is not None and tile_id != cache_tile_id:
                new_index, amount, cooldown = cache
                if cooldown > 0:
                    dest = get_variant(tile_id, tile, tile_id, tile[0], tile[1], new_index, cooldown)
                else:
                    dest = tile_id
                bucket = refills[dest]
                if bucket is None:
                    refills[dest] = [(sid, dmg, amount)]
                else:
                    bucket.append((sid, dmg, amount))
                edge_count += 1
            if edge_count >= 1_000_000:
                raise _TableBudgetReached

        return incoming, refills

    def _advance(self, deadline):
        # Expand one backward turn layer; more turns help only if they reduce required fluid.
        if perf_counter() >= deadline:
            raise _TableBudgetReached
        incoming = self._incoming
        refills = self._refills
        best_needed = self._best_needed
        capacity = self._capacity
        label_count = self._label_count
        following = {}
        for target, needed in self._layer.items():
            for source, spend in incoming[target]:
                required = needed + spend
                if required < best_needed[source]:
                    best_needed[source] = required
                    following[source] = required
            refill_edges = refills[target]
            if refill_edges is not None:
                for source, spend, refill in refill_edges:
                    # For a refill the tank cap applies before end-of-turn damage.
                    before_spending = needed + spend
                    if before_spending <= capacity:
                        required = before_spending - refill
                        if required < 0:
                            required = 0
                        if required < best_needed[source]:
                            best_needed[source] = required
                            following[source] = required
        if label_count + len(following) >= 500_000:
            raise _TableBudgetReached
        self._turns += 1
        turns = self._turns
        labels = self.labels
        for source, required in following.items():
            labels[source].append((-required, turns))
        self._label_count = label_count + len(following)
        self._layer = following
        if not following:
            self._incoming = None
            self._refills = None

    def _first_affordable(self, state_id, fluid):
        # Negative fluid requirements increase with turns, allowing binary search.
        best_needed = self._best_needed
        if self._layer and best_needed[state_id] > fluid:
            t0 = perf_counter()
            deadline = t0 + self._budget_remaining
            try:
                while self._layer and best_needed[state_id] > fluid:
                    self._advance(deadline)
            finally:
                self._budget_remaining -= perf_counter() - t0
        if best_needed[state_id] > fluid:
            return math.inf
        labels = self.labels[state_id]
        index = bisect_left(labels, (-fluid,))
        return labels[index][1] if index < len(labels) else math.inf

    def travel_turns(self, tile, fluid, cooldowns):
        estimate = self._first_affordable(self.free[tile], fluid)
        if estimate == math.inf:
            return math.inf
        by_tile = self.variants.get(tile)
        if by_tile is not None:
            for cache_index, timers in by_tile.items():
                state_id = timers.get(cooldowns[cache_index])
                if state_id is not None:
                    alt = self._first_affordable(state_id, fluid)
                    if alt > estimate:
                        estimate = alt
                        if estimate == math.inf:
                            return math.inf
        return estimate


def create_spiderman_problem(game):
    return SpiderManProblem(game)


def astar_search(problem, heuristic):
    """Return the goal node if found, None otherwise."""
    # Break f-ties toward smaller h (deeper g), then higher web fluid, then FIFO.
    counter = itertools.count()
    is_spiderman = type(problem) is SpiderManProblem
    root = search.Node(problem.initial)
    h_root = heuristic(root)
    if h_root == math.inf:
        return None
    root_tie = -root.state[1] if is_spiderman else 0
    open = [(root.path_cost + h_root, h_root, root_tie, next(counter), root)]
    best_g = {root.state: root.path_cost}

    while open:
        _, _, _, _, sigma = heapq.heappop(open)
        if sigma.path_cost > best_g[sigma.state]:
            continue
        if problem.goal_test(sigma.state):
            return sigma # Return the goal node if found - not the path to the goal node.

        if is_spiderman:
            g_prime = sigma.path_cost + 1
            for action, state_prime in problem._search_successors(sigma.state):
                if g_prime < best_g.get(state_prime, math.inf):
                    best_g[state_prime] = g_prime
                    sigma_prime = search.Node(state_prime, sigma, action, g_prime)
                    h_sigma_prime = heuristic(sigma_prime)
                    if h_sigma_prime < math.inf:
                        heapq.heappush(
                            open,
                            (g_prime + h_sigma_prime, h_sigma_prime, -state_prime[1], next(counter), sigma_prime),
                        )
        else:
            for sigma_prime in sigma.expand(problem):
                state_prime = sigma_prime.state
                g_prime = sigma_prime.path_cost
                if g_prime < best_g.get(state_prime, math.inf):
                    best_g[state_prime] = g_prime
                    h_sigma_prime = heuristic(sigma_prime)
                    if h_sigma_prime < math.inf:
                        heapq.heappush(open, (g_prime + h_sigma_prime, h_sigma_prime, 0, next(counter), sigma_prime))

    return None
