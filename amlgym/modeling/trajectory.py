import itertools
import random
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Optional, Set, Union

from unified_planning.io import PDDLReader
from unified_planning.model import Problem, UPState
from unified_planning.model.fluent import get_all_fluent_exp
from unified_planning.plans import ActionInstance

NEGATIVE_LITERAL = re.compile(r"\(\s*not\s*(\([^()]*\))\s*\)")


@dataclass(frozen=True)
class ObservedState:
    """
    The observation of a state, where atoms are strings in the PDDL syntax, e.g. ``(on a b)``.

    Args:
        positive (FrozenSet[str]): The atoms observed as true.
        negative (Optional[FrozenSet[str]]): The atoms observed as false, all other atoms are unknown. If None, the
            state is fully observed, and all atoms that are not positive are false.
    """
    positive: FrozenSet[str]
    negative: Optional[FrozenSet[str]] = None


@dataclass
class Trajectory:
    """
    A sequence of states and actions, starting and ending with a state.

    Args:
        states (List[Union[UPState, ObservedState, None]]): The simulator or observed states. A state is None if the
            action before it failed.
        actions (List[Union[ActionInstance, str]]): The simulator actions, or strings in the PDDL syntax, e.g.
            ``(stack a b)``.

    Example:
        .. code-block:: python

            from amlgym.benchmarks import get_domain_path, get_trajectories
            domain_path = get_domain_path('blocksworld')
            trajectory = get_trajectories('blocksworld')[0]
            trajectory.add_noise(noise=0.1, domain_path=domain_path).write('noisy_traj')
            trajectory.hide_literals(observability=0.7, domain_path=domain_path).write('partial_traj')

    """

    states: List[Union[UPState, ObservedState, None]]
    actions: List[Union[ActionInstance, str]]

    @classmethod
    def read(cls, file_path: str) -> 'Trajectory':
        """
        Read a trajectory from a file. If at least one state lists a negative literal, e.g. ``(not (on a b))``, the
        trajectory is partially observed and the atoms not listed are unknown, otherwise they are false.

        :param file_path: path of the trajectory
        :return: the trajectory
        :raises ValueError: if the file is not an alternating sequence of states and actions
        """
        with open(file_path, 'r') as f:
            blocks = re.findall(r"\(\s*:(state|action)\b((?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)", f.read())

        kinds = [kind for kind, _ in blocks]
        if len(kinds) % 2 == 0 or kinds != ['state' if i % 2 == 0 else 'action' for i in range(len(kinds))]:
            raise ValueError(f"{file_path} is not an alternating sequence of states and actions.")

        def read_atoms(literals: List[str]) -> FrozenSet[str]:
            return frozenset(f"({' '.join(l.strip()[1:-1].split())})" for l in literals)

        is_partial = any(NEGATIVE_LITERAL.search(content) for kind, content in blocks if kind == 'state')
        states, actions = [], []
        for kind, content in blocks:
            if kind == 'state':
                positive = read_atoms(re.findall(r"\([^()]*\)", NEGATIVE_LITERAL.sub('', content)))
                negative = read_atoms(NEGATIVE_LITERAL.findall(content)) if is_partial else None
                states.append(ObservedState(positive, negative))
            else:
                actions.extend(read_atoms([content.strip()]))

        return cls(states, actions)

    def add_noise(self, noise: float, domain_path: Optional[str] = None, seed: int = 123) -> 'Trajectory':
        """
        Create a noisy copy of the trajectory, by flipping the truth value of every observed atom in every state with a
        given probability. Unknown atoms remain unknown.

        :param noise: probability of flipping an atom, in [0, 1]
        :param domain_path: path of the PDDL domain, for knowing the atoms that are false, since the trajectory lists
            only the true ones. It is required unless the trajectory has simulator states or is partially observed
        :param seed: random seed for reproducibility; the same seed flips different atoms in different trajectories
        :return: the noisy trajectory
        :raises ValueError: if ``noise`` is not in [0, 1], or the domain is missing or does not match the
            trajectory
        """
        if not 0 <= noise <= 1:
            raise ValueError(f"noise must be in [0, 1], got {noise}")

        rng = self._get_rng(seed)
        observed_states = self._observe_states()
        is_full = any(s is not None and s.negative is None for s in observed_states)
        atoms = self._ground_atoms(domain_path) if is_full else []
        states = []
        for state in observed_states:
            if state is not None:
                observed = atoms if state.negative is None else sorted(state.positive | state.negative)
                positive = frozenset(a for a in observed if (a in state.positive) != (rng.random() < noise))
                negative = None if state.negative is None else frozenset(observed) - positive
                state = ObservedState(positive, negative)
            states.append(state)
        return Trajectory(states, list(self.actions))

    def hide_literals(self, observability: float, domain_path: Optional[str] = None, seed: int = 123) -> 'Trajectory':
        """
        Create a partially observed copy of the trajectory, by keeping every observed atom in every state with a given
        probability. The other atoms are unknown.

        :param observability: probability of keeping an atom, in [0, 1]
        :param domain_path: path of the PDDL domain, for knowing the atoms that are false, since the trajectory lists
            only the true ones. It is required unless the trajectory has simulator states or is partially observed
        :param seed: random seed for reproducibility; the same seed hides different atoms in different trajectories
        :return: the partially observed trajectory
        :raises ValueError: if ``observability`` is not in [0, 1], or the domain is missing or does not match the
            trajectory
        """
        if not 0 <= observability <= 1:
            raise ValueError(f"observability must be in [0, 1], got {observability}")

        rng = self._get_rng(seed)
        observed_states = self._observe_states()
        is_full = any(s is not None and s.negative is None for s in observed_states)
        atoms = self._ground_atoms(domain_path) if is_full else []
        states = []
        for state in observed_states:
            if state is not None:
                observed = atoms if state.negative is None else sorted(state.positive | state.negative)
                kept = frozenset(a for a in observed if rng.random() < observability)
                state = ObservedState(kept & state.positive, kept - state.positive)
            states.append(state)
        return Trajectory(states, list(self.actions))

    def __str__(self):

        def format_state(state: Optional[ObservedState]) -> str:
            if state is None:
                return "(:state )"
            literals = sorted(state.positive) + [f"(not {a})" for a in sorted(state.negative or ())]
            return f"(:state {' '.join(literals)})"

        states = [format_state(s) for s in self._observe_states()]
        blocks = [states[0]]
        for action, state in zip(self.actions, states[1:]):
            blocks.append(f"(:action {self._format_action(action)})")
            blocks.append(state)
        return '\n\n'.join(['(:trajectory', *blocks, ')'])

    def __repr__(self):
        return str(self)

    def write(self, file_path):
        with open(file_path, 'w') as f:
            f.write(str(self))

    @staticmethod
    def _format_action(action: Union[ActionInstance, str]) -> str:
        """
        Convert an action to the PDDL syntax, e.g. ``(stack a b)``.
        """
        if isinstance(action, str):
            return action
        return f"({repr(action).replace('(', ' ').replace(')', '').replace(',', '')})"

    def _observe_states(self) -> List[Optional[ObservedState]]:
        """
        Convert simulator states to fully observed states.
        """
        states = []
        for state in self.states:
            if isinstance(state, UPState):
                atoms = re.findall(r'(\w+(?:\([^\)]*\))?)\s*:\s*true', str(state))
                state = ObservedState(frozenset(self._format_atom(a) for a in atoms))
            states.append(state)
        return states

    @staticmethod
    def _format_atom(atom: str) -> str:
        """
        Convert an atom from the unified-planning syntax to the PDDL one, e.g. from ``on(a, b)`` to ``(on a b)``.
        """
        return f"({' '.join(re.split(r'[(), ]+', atom)).strip()})"

    def _get_rng(self, seed: int) -> random.Random:
        """
        Create a random number generator that depends on both the seed and the trajectory. Otherwise, the same seed
        would modify the same atoms in all trajectories.
        """
        return random.Random(f"{seed} {self}")

    def _ground_atoms(self, domain_path: Optional[str]) -> List[str]:
        """
        Compute all atoms that can be true in the trajectory, sorted for reproducibility.

        :param domain_path: path of the PDDL domain, not used if there are simulator states
        :return: all well-typed atoms with the trajectory objects and the domain constants
        """
        # All objects and their types are known by the simulator
        simulator_state = next((s for s in self.states if isinstance(s, UPState)), None)
        if simulator_state is not None:
            problem = simulator_state._fluent_set
            return sorted(self._format_atom(str(e)) for f in problem.fluents for e in get_all_fluent_exp(problem, f))

        if domain_path is None:
            raise ValueError("`domain_path` is required for knowing the atoms that are false, since the trajectory "
                             "lists only the true ones.")

        domain = PDDLReader().parse_problem(domain_path)
        objects_by_type: Dict[str, List[str]] = defaultdict(list)
        for obj, types in self._get_objects_types(domain).items():
            for t in types:
                objects_by_type[t].append(obj)
        return sorted(f"({' '.join((f.name, *objects))})"
                      for f in domain.fluents
                      for objects in itertools.product(*(objects_by_type[p.type.name] for p in f.signature)))

    def _get_objects_types(self, domain: Problem) -> Dict[str, Set[str]]:
        """
        Get the types of the domain constants and of the trajectory objects. The latter are not specified in the
        trajectory, hence they are the types of the predicate and action parameters replaced by the objects.

        :param domain: the domain of the trajectory
        :return: the names of all types of every object, including their ancestors
        :raises ValueError: if a literal or action does not match the domain signatures
        """
        objects_types = defaultdict(set)
        for obj in domain.all_objects:
            objects_types[obj.name].update(t.name for t in obj.type.ancestors)

        literals = set()
        for state in self._observe_states():
            if state is not None:
                literals.update(state.positive, state.negative or ())
        predicates = {f.name: f.signature for f in domain.fluents}
        operators = {a.name: a.parameters for a in domain.actions}
        actions = {self._format_action(a) for a in self.actions}
        for elements, signatures in ((literals, predicates), (actions, operators)):
            for element in elements:
                name, *objects = element[1:-1].split()
                if name not in signatures or len(signatures[name]) != len(objects):
                    raise ValueError(f"{element} does not match any predicate or action signature of the domain.")
                for obj, param in zip(objects, signatures[name]):
                    objects_types[obj].update(t.name for t in param.type.ancestors)
        return objects_types
