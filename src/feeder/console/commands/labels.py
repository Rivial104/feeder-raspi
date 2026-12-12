"""`labels`: species labelling progress."""

from __future__ import annotations

from collections.abc import Sequence

from feeder.console.base import CommandContext, ConsoleCommand, ConsoleOutput, Level, cmd
from feeder.vision.species import SPECIES_BY_ID


class LabelsCommand(ConsoleCommand):
    name = "labels"
    summary = "bird species labels: progress and export"
    usage = "labels"
    help = (
        "Show how many photos have species labels and how many bird photos still need one.\n"
        "Label photos in the gallery; download the training set from /api/dataset.zip."
    )

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        out = ConsoleOutput()
        service = ctx.captures
        if service is None:
            return out.info("captures are disabled")
        summary = service.store.label_summary()
        out.info(
            f"labeled photos {summary['labeled_captures']}, "
            f"birds still unlabeled {summary['unlabeled_birds']}"
        )
        for sid, n in summary["per_species"].items():  # already sorted by count
            sp = SPECIES_BY_ID.get(sid)
            name = (f"{sp.name} · {sp.latin}" if sp.latin else sp.name) if sp else sid
            out.info(f"{name:<44}{n:>5}")
        return out.parts(
            Level.INFO,
            "label photos in the gallery; export the training set with ",
            cmd("GET /api/dataset.zip"),
        )
