"""Recursive decomposer (ADR-009 / LIT-042) — unit tests.

`decompose_step` is the pure policy layer the worker calls once per document
inbox row: given a node's content (and its parent's reference frame + prose
gist), it returns a ``StepResult`` — this node's reference frame, the immediate
child texts to enqueue ([] means the node is atomic — a leaf), its canonical
self-contained ``text``, and its one-sentence ``gist``. The LLM split is
injected as a `splitter`, so the recursion policy is exercised
deterministically without a model.
"""

from __future__ import annotations

from pesto_core.document.decompose import SplitResult, StepResult, decompose_step
from pesto_core.reference_frame.schemas import ReferenceFrame


def _rf(field: str = "doc", goals: list[str] | None = None) -> ReferenceFrame:
    return ReferenceFrame(field=field, goals=goals or [])


class FakeSplitter:
    """Simulates the LLM split call.

    `tree` maps content -> SplitResult. Records every call so tests can assert
    the parent reference frame and prose gist are threaded through.
    """

    def __init__(self, tree: dict[str, SplitResult]) -> None:
        self.tree = tree
        self.calls: list[tuple[str, ReferenceFrame | None, str | None]] = []

    async def __call__(
        self,
        content: str,
        parent_rf: ReferenceFrame | None,
        parent_gist: str | None,
    ) -> SplitResult:
        self.calls.append((content, parent_rf, parent_gist))
        return self.tree.get(content, SplitResult(ReferenceFrame(), []))


async def test_atomic_content_is_a_leaf_with_canonical_text():
    splitter = FakeSplitter(
        {
            "a single fact": SplitResult(
                _rf(goals=["g"]),
                [],
                text="The document states a single fact.",
                gist="One fact.",
            )
        }
    )
    result = await decompose_step("a single fact", splitter=splitter)
    assert isinstance(result, StepResult)
    assert result.is_atomic
    assert result.children == []
    assert result.reference_frame.goals == ["g"]
    assert result.text == "The document states a single fact."
    assert result.gist == "One fact."


async def test_document_splits_into_children_with_a_gist():
    splitter = FakeSplitter(
        {
            "full doc": SplitResult(
                _rf(field="research"),
                ["section one", "section two"],
                gist="A research document.",
            )
        }
    )
    result = await decompose_step("full doc", splitter=splitter)
    assert not result.is_atomic
    assert result.children == ["section one", "section two"]
    # an internal node still carries a (gist) reference frame + prose gist
    assert result.reference_frame.field == "research"
    assert result.gist == "A research document."


async def test_children_are_generated_with_parent_rf_and_gist():
    parent = _rf(field="research", goals=["explain X"])
    splitter = FakeSplitter({"section": SplitResult(_rf(), ["fact"])})
    await decompose_step(
        "section", splitter=splitter, parent_rf=parent, parent_gist="About X."
    )
    # the splitter must receive the parent context so children inherit it
    assert splitter.calls == [("section", parent, "About X.")]


async def test_max_depth_forces_atomic_but_keeps_canonical_text():
    # LIT-042: the rewrite is unconditional, so a depth-capped leaf persists a
    # self-contained rendering instead of the raw multi-fact blob.
    splitter = FakeSplitter(
        {"x": SplitResult(_rf(), ["a", "b", "c"], text="Canonical x.", gist="X.")}
    )
    result = await decompose_step("x", splitter=splitter, depth=4, max_depth=4)
    assert result.is_atomic
    assert result.children == []
    assert result.text == "Canonical x."
    # the node still gets its reference frame from the splitter
    assert splitter.calls == [("x", None, None)]


async def test_empty_content_is_atomic_without_calling_the_splitter():
    splitter = FakeSplitter({})
    result = await decompose_step("   ", splitter=splitter)
    assert result.is_atomic
    assert result.children == []
    assert result.text is None
    assert result.gist is None
    assert splitter.calls == []  # no LLM call wasted on whitespace
