"""Run delegated review sessions independently from management turns."""

import asyncio
import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mimir_pm_bot.adapters.acp import ACPError, Agent
from mimir_pm_bot.adapters.github import GitHub, GitHubError
from mimir_pm_bot.adapters.review_store import ReviewStore
from mimir_pm_bot.application.review_quality import (
    ChangedFile,
    InvalidReport,
    index_file,
    render_report,
    stage_prompt,
)


class ReviewWorker:
    def __init__(
        self,
        store: ReviewStore,
        github: GitHub,
        directory: Path,
        agent: Callable[[Path, str], Agent],
        mcp: list[dict[str, Any]],
        context: Callable[[int], list[dict[str, Any]]],
    ) -> None:
        self.store, self.github, self.directory = store, github, directory
        self.agent, self.mcp, self.context = agent, mcp, context

    async def context_matches(self, row: sqlite3.Row) -> bool:
        ident = row["review"] if "review" in row.keys() else row["id"]
        snapshot = self.directory / str(ident) / (row["base"] + "-" + row["head"]) / "snapshot.json"

        def matches() -> bool:
            try:
                raw = snapshot.read_bytes()
            except FileNotFoundError:
                return False
            if row["snapshot_hash"] and hashlib.sha256(raw).hexdigest() != row["snapshot_hash"]:
                return False
            return bool(json.loads(raw)["linked_issues"] == self.context(row["pull"]))

        return await asyncio.to_thread(matches)

    async def jobs(self, interval: float) -> None:
        while True:
            row = await asyncio.to_thread(self.store.next_job)
            if row:
                try:
                    await self.review(row)
                except (ACPError, OSError, ValueError, KeyError, TypeError) as exc:
                    await asyncio.to_thread(
                        self.store.retry,
                        row,
                        (str(exc) if isinstance(exc, ACPError) else type(exc).__name__),
                        max(time.time() + 15, getattr(exc, "due", 0)),
                        permanent=isinstance(exc, InvalidReport)
                        or isinstance(exc, GitHubError)
                        and exc.state == "failed",
                    )
            await asyncio.sleep(interval)

    async def review(self, row: sqlite3.Row) -> None:
        ident, pull = row["id"], row["pull"]
        base, head, title, description = await self.github.pull_version(pull)
        if row["base"] and (base, head) != (row["base"], row["head"]):
            await asyncio.to_thread(self.store.retry, row, "PR version changed", 0, reset=True)
            return
        if row["state"] == "ready":
            if not await self.context_matches(row):
                await asyncio.to_thread(
                    self.store.retry, row, "Issue context changed", 0, reset=True
                )
                return
            await asyncio.to_thread(self.store.complete, row)
            return
        staged = row["pipeline"] == 2
        if staged and row["base"] and not await self.context_matches(row):
            await asyncio.to_thread(self.store.retry, row, "Issue context changed", 0, reset=True)
            return
        directory = self.directory / str(ident) / (base + "-" + head)
        snapshot_path = directory / "snapshot.json"
        if staged and row["snapshot_hash"]:
            raw = await asyncio.to_thread(snapshot_path.read_bytes)
            if hashlib.sha256(raw).hexdigest() != row["snapshot_hash"]:
                await asyncio.to_thread(self.store.retry, row, "Snapshot changed", 0, reset=True)
                return
            evidence = json.loads(raw)
        else:
            files, complete = await self.github.patches(pull)
            evidence = dict(
                repository=self.github.repo,
                pull=pull,
                base=base,
                head=head,
                title=title,
                description=description,
                request=json.loads(row["request"]),
                linked_issues=await asyncio.to_thread(self.context, pull),
                files=files,
                complete_file_list=complete,
                ci_evidence=await self.github.checks(head),
            )
            if staged:
                evidence["change_index"] = [index_file(file).model_dump() for file in files]
            if (await self.github.pull_version(pull))[:2] != (base, head):
                await asyncio.to_thread(
                    self.store.retry, row, "PR changed during snapshot", 0, reset=True
                )
                return
            raw = json.dumps(evidence, ensure_ascii=False).encode()

            def snapshot() -> None:
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                temp = directory / "snapshot.tmp"
                temp.write_bytes(raw)
                temp.replace(snapshot_path)

            await asyncio.to_thread(snapshot)
        digest = hashlib.sha256(raw).hexdigest() if staged else None
        await asyncio.to_thread(self.store.checkpoint, ident, base, head, row["session"], digest)
        agent = self.agent(directory, row["session"] or "")
        agent.review_output = True
        try:
            await agent.start(mcp=self.mcp)
            await asyncio.to_thread(self.store.checkpoint, ident, base, head, agent.session, digest)
            if not await asyncio.to_thread(self.store.running, ident):
                return
            prompt = (
                row["prompt"]
                + "\n"
                + json.dumps(
                    {
                        k: v
                        for k, v in evidence.items()
                        if k
                        not in (
                            "change_index",
                            "description",
                            "files",
                            "linked_issues",
                            "ci_evidence",
                            "architecture_at_base",
                        )
                    },
                    ensure_ascii=False,
                )
            )
            phase = row["phase"]
            if staged:
                prompt += stage_prompt(phase, row["candidates"])
            answer = await self.response(agent, ident, prompt)
            if answer is None:
                return
            if not answer and (not staged or phase == "discovery"):
                raise ACPError("Reviewer returned an incomplete response")
            if staged and phase == "discovery":
                await asyncio.to_thread(self.store.advance, ident, "validation", answer)
                return
            if staged:
                try:
                    index = [ChangedFile.model_validate(file) for file in evidence["change_index"]]
                    answer = render_report(answer, index, evidence["complete_file_list"])
                except ValueError as exc:
                    if phase == "repair":
                        raise InvalidReport("Invalid corrected review") from exc
                    await asyncio.to_thread(self.store.advance, ident, "repair", row["candidates"])
                    return
            await asyncio.to_thread(self.store.save, ident, answer)
        finally:
            await agent.close()

    async def response(self, agent: Agent, ident: int, prompt: str) -> str | None:
        task = asyncio.create_task(agent.prompt(prompt))
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=1)
                if not await asyncio.to_thread(self.store.running, ident):
                    await agent.cancel()
                    return None
            if await task != "end_turn" or agent.overflow:
                raise ACPError("Reviewer returned an incomplete response")
            return agent.text.strip()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def publications(self, interval: float) -> None:
        while True:
            row = await asyncio.to_thread(self.store.next_action)
            if row:
                try:
                    await self.publish(row)
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    # A lost POST receipt can only be resolved through a read.
                    state = (
                        "unknown" if row["state"] == "unknown" else getattr(exc, "state", "unknown")
                    )
                    await asyncio.to_thread(
                        self.store.settle,
                        row,
                        state,
                        "GitHub comment delivery needs verification."
                        if state in ("unknown", "failed")
                        else "",
                        due=max(time.time() + 60, getattr(exc, "due", 0)),
                    )
            await asyncio.sleep(interval)

    async def publish(self, row: sqlite3.Row) -> None:
        async def settle(state: str, message: str, url: str | None = None, due: float = 0) -> None:
            await asyncio.to_thread(self.store.settle, row, state, message, url, due)

        pull = row["pull"]
        if row["state"] == "unknown":
            url = await self.github.find_review_comment(pull, row["marker"])
            if url:
                await settle("posted", url, url)
            else:
                await settle("unknown", "", due=time.time() + 300)
            return
        if row["review_state"] != "done" or (await self.github.pull_version(pull))[:2] != (
            row["base"],
            row["head"],
        ):
            await settle("stale", "This review cannot be published. Please request a fresh review.")
            return
        if not await self.context_matches(row):
            await settle("stale", "Issue context changed. Please request a fresh review.")
            return
        outcome = await asyncio.to_thread(self.store.begin_post, row)
        if outcome == "send":
            body = f"Review of `{row['head']}`\n\n{row['result']}\n\n{row['marker']}"
            url = await self.github.post_review_comment(pull, body)
            await settle("posted", url, url)
        elif outcome.startswith("https://"):
            await settle("posted", outcome, outcome)
        else:
            await settle("blocked", "Publication deferred: " + outcome)
