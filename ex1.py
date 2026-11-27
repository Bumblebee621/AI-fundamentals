import search
import random
import math
import itertools


ids = ["212268379", "211579644"]


class SpiderManProblem(search.Problem):
    """This class implements the Spider-Man web-swinging problem according to the
    problem description file."""

    def __init__(self, initial):
        """Build the static city data and the initial search state."""
        city_map = initial["map"]
        heights = initial["heights"]
        spiderman = initial["spiderman"]
        self.swing_range = spiderman["swing_range"]
        self.max_web_fluid = spiderman["max_web_fluid"]
        self.villain_damage = spiderman["villain_damage"]

        # The reachable swing destinations and their costs depend only on the map.
        rows, columns = len(city_map), len(city_map[0])
        directions = ((-1, 0), (1, 0), (0, -1), (0, 1))
        self.swing_costs = {}
        for row, tiles in enumerate(city_map):
            for column, tile in enumerate(tiles):
                if tile == "I":
                    continue
                location = (row, column)
                if tile == "D":
                    self.destination = location

                costs = {}
                for row_step, column_step in directions:
                    for distance in range(1, self.swing_range + 1):
                        target_row = row + distance * row_step
                        target_column = column + distance * column_step
                        if not (0 <= target_row < rows and 0 <= target_column < columns):
                            break
                        if city_map[target_row][target_column] == "I":
                            break
                        height_change = heights[target_row][target_column] - heights[row][column]
                        costs[(target_row, target_column)] = distance + max(0, height_change)
                self.swing_costs[location] = costs

        self.villain_cycles = []
        for patrol in initial["villains"].values():
            path = tuple(tuple(location) for location in patrol)
            # Walk back along the same path without repeating the endpoints.
            self.villain_cycles.append(path + path[-2:0:-1])
        self.patrol_period = math.lcm(*(len(cycle) for cycle in self.villain_cycles))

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

    def actions(self, state):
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
        for cycle in self.villain_cycles:
            if cycle[next_phase % len(cycle)] == location:
                fluid -= self.villain_damage

        if fluid < 0:
            return None
        return (location, fluid, next_phase, tuple(next_cooldowns), False)

    def goal_test(self, state):
        """Return True once Spider-Man has executed the finish action."""
        return state[-1]

    def h(self, node):
        """
        Heuristic function for A* search.
        Estimates the minimum number of turns needed to reach the goal.
        """
        raise NotImplementedError


def create_spiderman_problem(game):
    return SpiderManProblem(game)


def astar_search(problem, heuristic):
    """Return the goal node if found, None otherwise."""
    
    raise NotImplementedError
