from typing import List

from pydantic import BaseModel

# Domains: ReferenceFrame keys whose values are lists (goals, entities, etc.).
# LTM: Actions (sentences), Domains (these keys), Values (items in each list).
DOMAINS = ("goals", "entities", "emotional_valence", "temporal_scope", "constraints")

# Shared values in these domains create action_links. Overlap is exact after
# normalization, or a whole-word span with a stopword guard
# (long_term/links.py). Valence stays in DOMAINS so it is stored and
# searchable; it is not a link key. Time is a closed three-word vocabulary
# and is not a link key either. The markers "job" and "identity" are
# exact-only (reference_frame/markers.py).
LINKING_DOMAINS = ("goals", "entities", "constraints")


class ReferenceFrame(BaseModel):
    goals: List[str] = []  # purpose of user
    entities: List[str] = []  # objects, people, places
    emotional_valence: List[str] = []  # sentiment of the user
    temporal_scope: List[str] = []  # past,present,future
    constraints: List[str] = []  # blockers, limitations, hard dependencies
    field: str = ""  # work, personal, social (context/category of the action)

    def to_dict(self):
        return self.model_dump()

    @classmethod
    def from_dict(cls, data: dict):
        return cls(**data)
