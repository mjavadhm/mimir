"""Explicit live comparison. Store observations outside Git; never publish them."""

import argparse
import asyncio
import hashlib
import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from mimir_pm_bot.adapters.acp import ACPError, Agent
from mimir_pm_bot.application.review_quality import index_file, render_report, stage_prompt

ROOT = Path(__file__).resolve().parents[1]


async def ask(agent: Agent, prompt: str) -> str:
    if await agent.prompt(prompt) != "end_turn" or agent.overflow:
        raise ACPError("Incomplete turn")
    return agent.text.strip()


async def compare(model: str, output: Path) -> None:
    baseline = await asyncio.to_thread(
        subprocess.check_output, ["git", "show", "b4ea2de:prompts/reviewer.md"], cwd=ROOT, text=True
    )
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=False)
    for sample in sorted((ROOT / "tests/fixtures/review_quality").glob("*.json")):
        case = json.loads(sample.read_text())
        data = case["snapshot"]
        index = [index_file(f) for f in data["files"]]
        for pipeline in ("baseline", "candidate"):
            with tempfile.TemporaryDirectory() as work:
                directory = Path(work)
                evidence = dict(data)
                if pipeline == "candidate":
                    evidence["change_index"] = [f.model_dump() for f in index]
                (directory / "snapshot.json").write_text(json.dumps(evidence))
                agent = Agent(directory, "", shutil.which("agy-cli") or "agy-cli", True)
                agent.review_output = True
                result = dict(
                    case=sample.stem,
                    pipeline=pipeline,
                    expected=case["expected"],
                    snapshot_sha256=hashlib.sha256(sample.read_bytes()).hexdigest(),
                )
                start = time.monotonic()
                try:
                    await agent.start(mcp=[])
                    await agent.select_model(model)
                    result["model"] = agent.model

                    if pipeline == "baseline":
                        result["response"] = await ask(agent, baseline)
                    else:
                        candidates = await ask(agent, baseline + stage_prompt("discovery", None))
                        result["candidates"] = candidates
                        for phase in ("validation", "repair"):
                            raw = await ask(agent, baseline + stage_prompt(phase, candidates))
                            try:
                                result["response"] = render_report(
                                    raw, index, data["complete_file_list"]
                                )
                                break
                            except ValueError:
                                if phase == "repair":
                                    raise RuntimeError("Invalid corrected report") from None
                except (ValueError, RuntimeError) as exc:
                    result["error"] = str(exc)
                    raise
                finally:
                    await agent.close()
                    (output / f"{sample.stem}-{pipeline}.json").write_text(
                        json.dumps(
                            dict(result, elapsed_seconds=time.monotonic() - start),
                            indent=2,
                            ensure_ascii=False,
                        )
                    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(compare(args.model, args.output))
