import abc
from dataclasses import dataclass
from typing import List

from amlgym.modeling.trajectory import NEGATIVE_LITERAL


@dataclass
class PassiveAlgorithmAdapter(abc.ABC):
    """
    An abstract class for an action model learning algorithm, which defines the abstract interface that must be
    implemented by every (subclass) algorithm adapter to enable automated evaluation.
    """

    @abc.abstractmethod
    def learn(self,
              domain_path: str,
              trajectory_paths: List[str]) -> str:
        """
        Learns a PDDL action model from:
         (i)    a (possibly empty) input model which is required to specify the predicates and operators signature;
         (ii)   a list of trajectory file paths.

        :parameter domain_path: input PDDL domain file path
        :parameter trajectory_paths: list of trajectory file paths

        :return: a string representing the learned PDDL model
        """
        raise NotImplementedError

    def _require_full_observability(self, trajectory_paths: List[str]) -> None:
        """
        Check that trajectories follow the convention for full observability, i.e. states list only positive literals.
        To be called by algorithms that do not support partial observability.

        :parameter trajectory_paths: list of trajectory file paths

        :raises ValueError: if a trajectory lists negative literals
        """
        for traj_path in trajectory_paths:
            with open(traj_path, 'r') as f:
                is_partial = NEGATIVE_LITERAL.search(f.read()) is not None
            if is_partial:
                raise ValueError(f"{type(self).__name__} does not support partial observability, but {traj_path} lists "
                                 f"negative literals, i.e. its missing atoms are unknown. For full observability, "
                                 f"states must list only positive literals.")
