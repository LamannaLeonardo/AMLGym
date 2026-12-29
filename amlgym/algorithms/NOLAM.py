import os

import itertools
import shutil
from collections import defaultdict
from dataclasses import dataclass, field

from unified_planning.model import Fluent, Problem
import re
from typing import AbstractSet, List, Dict, Optional, Set, Tuple, ClassVar, OrderedDict
from amlgym.algorithms.PassiveAlgorithmAdapter import PassiveAlgorithmAdapter
from unified_planning.io import PDDLReader

from nolam.algorithm.Action import Action
from nolam.algorithm.Learner import Learner
from nolam.algorithm.Observation import Observation
from nolam.algorithm.Trace import Trace
from nolam.algorithm.noise import estimate_noise

from amlgym.modeling.trajectory import NEGATIVE_LITERAL


@dataclass
class NOLAM(PassiveAlgorithmAdapter):
    """
    Adapter class for running the NOLAM algorithm: "Action Model Learning from Noisy
    Traces: a Probabilistic Approach", L. Lamanna and L. Serafini, Proceedings of the
    Thirty-Fourth International Conference on Automated Planning and Scheduling, 2024.
    https://ojs.aaai.org/index.php/ICAPS/article/view/31493

    Args:
        noise (float): The observation noise, i.e. the probability that an observed literal is flipped. If None
            (default), it is estimated from the trajectories assuming it is lower than 0.5, and the estimate is
            stored in `estimated_noise`.
        seed (int): Random seed for breaking ties among equally likely preconditions and effects.

    Example:
        .. code-block:: python

            from amlgym.algorithms import get_algorithm
            nolam = get_algorithm('NOLAM')
            model = nolam.learn('path/to/domain.pddl', ['path/to/trace0', 'path/to/trace1'])
            print(model)
            print(nolam.estimated_noise)

    """
    _reference: ClassVar[OrderedDict[str, str]] = {
        'Authors': "L. Lamanna and L. Serafini",
        'Title': "Action Model Learning from Noisy Traces: a Probabilistic Approach",
        'Venue': "International Conference on Automated Planning and Scheduling",
        'Year': 2024,
        'URL': "https://ojs.aaai.org/index.php/ICAPS/article/view/31493",
    }

    noise: Optional[float] = None
    seed: int = 123
    estimated_noise: Optional[float] = field(default=None, init=False)

    def learn(self,
              domain_path: str,
              trajectory_paths: List[str]) -> str:

        self.estimated_noise = self._estimate_noise(domain_path, trajectory_paths) if self.noise is None else None
        noise = self.estimated_noise if self.noise is None else self.noise

        # Fill input trajectories with some (i.e. `relevant`) missing literals
        if os.path.exists('tmp'):
            if not os.path.isdir("tmp"):
                os.remove("tmp")
            else:
                shutil.rmtree('tmp')

        os.makedirs('tmp', exist_ok=True)
        filled_traj_paths = []
        for i, traj_path in enumerate(trajectory_paths):
            filled_traj = self._preprocess_trace(domain_path, traj_path)  # add relevant negative literals
            filled_traj_paths.append(f"tmp/{i}_traj_filled")
            with open(f"tmp/{i}_traj_filled", "w") as f:
                f.write(filled_traj)

        # Learn an action model
        model = Learner().learn(domain_path, filled_traj_paths, e=noise, seed=self.seed)

        # Remove temporary files
        shutil.rmtree('tmp')

        return str(model)

    def _estimate_noise(self, domain_path: str, trajectory_paths: List[str]) -> float:
        """
        Estimate the observation noise from the literals that actions cannot change. This requires all negative
        literals, rather than only the ones relevant for learning: the noise would be underestimated if the negative
        observations of some literals were missing.

        :parameter domain_path: path to the input domain file
        :parameter trajectory_paths: list of trajectory file paths

        :return: the estimated noise
        """
        domain = PDDLReader().parse_problem(domain_path)

        # Build the traces in memory, since writing and parsing all negative literals is slow with many objects
        traces = []
        for traj_path in trajectory_paths:
            states, negatives, actions, objects_types = self._parse_trace(domain, traj_path)
            atoms = {l: self._to_nolam_atom(l)
                     for atom in domain.fluents
                     for l in self._ground_atoms(atom, objects_types)}
            for s, neg in zip(states, negatives):
                self._require_observed(atoms.keys(), s, neg, traj_path)
            # Create negative literals once, so that states share the same strings
            negated = {l: f"not_{a}" for l, a in atoms.items()}
            observations = [Observation([a if l in s else negated[l] for l, a in atoms.items()]) for s in states]
            traces.append(Trace(traj_path, observations, [Action(a['name'], a['objs']) for a in actions]))

        return estimate_noise(traces, constants=[o.name for o in domain.all_objects])

    @staticmethod
    def _require_observed(atoms: AbstractSet[str], positive: Set[str], negative: Set[str], traj_path: str) -> None:
        """
        Check that no atom is unknown in a state. If a state lists no negative literals, its missing atoms are false.

        :param atoms: the atoms that must be observed
        :param positive: the atoms listed as positive literals in the state
        :param negative: the atoms listed as negative literals in the state
        :param traj_path: path to the trajectory file

        :raises ValueError: if an atom is unknown
        """
        if len(negative) == 0:
            return
        # Atoms repeating an object, e.g. (on a a), can be omitted since they are typically never true
        unknown = sorted(l for l in atoms - positive - negative if len(set(l[1:-1].split()[1:])) == len(l.split()) - 1)
        if len(unknown) > 0:
            raise ValueError(f"NOLAM does not support partial observability, but {len(unknown)} atoms are unknown in a "
                             f"state of {traj_path}, e.g. {unknown[0]}. For full observability, states must list "
                             f"either only positive literals or all positive and negative literals.")

    @staticmethod
    def _to_nolam_atom(literal: str) -> str:
        """
        Convert a positive literal from the PDDL syntax to the NOLAM one, e.g. from (on a b) to p_on(a,b).
        """
        predicate, *objects = literal[1:-1].split()
        # The prefix prevents confusing predicates such as `not_allergic` with the negation of `allergic`
        return f"p_{predicate}({','.join(objects)})"

    @staticmethod
    def _ground_atoms(atom: Fluent,
                      objects: Dict[str, Set[str]]) -> Set[str]:
        """
        Ground a lifted atom with a set of objects by checking object types are in the atom signature

        :param atom: a lifted atom
        :param objects: dictionary where keys are object ids and values object types

        :return: set of grounded atoms
        """
        atom_objs = [[o for o, o_types in objects.items() if param.type.name in o_types]
                     for param in atom.signature]
        if len(atom_objs) == 0:
            return {f"({atom.name})"}
        return {f"({atom.name} {' '.join(comb)})" for comb in itertools.product(*atom_objs)}

    @staticmethod
    def _parse_trace(domain: Problem,
                     traj_path: str) -> Tuple[List[Set[str]], List[Set[str]], List[Dict], Dict[str, Set[str]]]:
        """
        Parse a trajectory file.

        :param domain: the input domain
        :param traj_path: path to the trajectory file

        :return: the atoms listed as positive literals in every state, the ones listed as negative literals, the name
            and objects of every action, and the types of every object
        """
        with open(traj_path, 'r') as f:
            traj_str = f.read()
            traj_str = re.sub(r' +', ' ', traj_str)  # format extra spaces

        states = [r.strip()[len('(:state'):] for r in traj_str.split('\n') if r.strip().startswith('(:state ')]
        actions = [{'name': a.split()[0], 'objs': a.split()[1:] if len(a.split()) > 1 else list()}
                   for a in re.findall(r"\(:action\s+\((.*?)\)\)", traj_str)]

        # Separate explicit negative literals, otherwise their atoms would be considered positive
        negatives = [set(NEGATIVE_LITERAL.findall(s)) for s in states]
        states = [NEGATIVE_LITERAL.sub('', s) for s in states]
        states = [{e.strip() for e in re.findall(r"\([^()]*\)", s)
                   if not len(e.replace('(and', '').replace(')', '').strip()) == 0}
                  for s in states]

        # for every object, get all types compatible with the predicate signature of observable atoms
        objects_types = defaultdict(set)
        for s in states:
            for l in s:
                pred, *objs = l[1:-1].split()
                for k, o in enumerate(objs):
                    objects_types[o].add(domain.fluent(pred).signature[k].type.name)

        return states, negatives, actions, objects_types

    def _preprocess_trace(self, domain_path: str, traj_path: str) -> str:
        """
        Format the trajectory to make it compliant with the algorithm, by explicitly
        stating negative literals.

        :parameter domain_path: path to the input domain file
        :parameter traj_path: path to the trajectory file

        :return: a string representing the formatted trajectory
        """

        domain = PDDLReader().parse_problem(domain_path)
        states, negatives, actions, objects_types = self._parse_trace(domain, traj_path)
        states = [{'pos': s, 'neg': set()} for s in states]

        for i in range(len(states) - 1):
            s = states[i]

            # Compute all literals involving next action objects
            action_objs = {o: objects_types[o] for o in actions[i]['objs']}

            relevant_literals = set()
            for atom in domain.fluents:
                relevant_literals = relevant_literals.union(self._ground_atoms(atom, action_objs))
            for k in (i, i + 1):
                self._require_observed(relevant_literals, states[k]['pos'], negatives[k], traj_path)

            # Add missing negative literals to prev state
            neg = relevant_literals - s['pos']
            s['neg'] = s['neg'].union({f"(not {l})" for l in neg})

            # Add missing negative literals to next state
            neg = relevant_literals - states[i+1]['pos']
            states[i+1]['neg'] = states[i+1]['neg'].union({f"(not {l})" for l in neg})

        traj_str = "(:observation "
        for i in range(len(states) - 1):
            traj_str += f"\n\n(:state {' '.join(states[i]['pos'].union(states[i]['neg']))})"
            if len(actions[i]['objs']) > 0:
                traj_str += f"\n\n(:action ({actions[i]['name']} {' '.join(actions[i]['objs'])}))"
            else:
                traj_str += f"\n\n(:action ({actions[i]['name']}))"

        traj_str += f"\n\n(:state {' '.join(states[-1]['pos'].union(states[-1]['neg']))})\n\n)"

        return traj_str
