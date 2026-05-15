"""Exercise 4 - Structured SQLite audit trail + durable checkpointer."""

from __future__ import annotations

import argparse
import asyncio
import os
import time
import uuid

from dotenv import load_dotenv
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from rich.console import Console
from rich.panel import Panel

from common.db import db_path, write_audit_event
from common.github import fetch_pr, post_review_comment
from common.llm import get_llm
from common.schemas import (
    AUTO_APPROVE_THRESHOLD,
    ESCALATE_THRESHOLD,
    AuditEntry,
    PRAnalysis,
    ReviewState,
    risk_level_for,
)


console = Console()
AGENT_ID = "pr-review-agent@v0.1"


async def audit(state: ReviewState, entry: AuditEntry) -> None:
    await write_audit_event(thread_id=state["thread_id"], pr_url=state["pr_url"], entry=entry)


async def node_fetch_pr(state: ReviewState) -> dict:
    console.print("[cyan]-> fetch_pr[/cyan]")
    t0 = time.monotonic()
    with console.status("[dim]Fetching PR from GitHub...[/dim]"):
        pr = fetch_pr(state["pr_url"])
    console.print(f"  [green]ok[/green] {len(pr.files_changed)} files, head {pr.head_sha[:7]}")
    await audit(state, AuditEntry(
        agent_id=AGENT_ID,
        action="fetch_pr",
        confidence=0.0,
        risk_level="med",
        decision="pending",
        reason=f"Fetched {len(pr.files_changed)} files, head={pr.head_sha[:7]}",
        execution_time_ms=int((time.monotonic() - t0) * 1000),
    ))
    return {"pr_title": pr.title, "pr_diff": pr.diff, "pr_files": pr.files_changed, "pr_head_sha": pr.head_sha}


async def node_analyze(state: ReviewState) -> dict:
    console.print("[cyan]-> analyze[/cyan]")
    t0 = time.monotonic()
    llm = get_llm().with_structured_output(PRAnalysis)
    with console.status("[dim]LLM reviewing the diff...[/dim]"):
        analysis = await llm.ainvoke([
            {
                "role": "system",
                "content": (
                    "Senior reviewer. Structured output. If confidence is below 60%, "
                    "populate escalation_questions with 2-4 specific, context-rich "
                    "questions that reference the relevant file or section in the diff."
                ),
            },
            {"role": "user", "content": f"Title: {state['pr_title']}\nDiff:\n{state['pr_diff']}"},
        ])
    console.print(f"  [green]ok[/green] confidence={analysis.confidence:.0%}, {len(analysis.comments)} comment(s)")
    await audit(state, AuditEntry(
        agent_id=AGENT_ID,
        action="analyze",
        confidence=analysis.confidence,
        risk_level=risk_level_for(analysis.confidence),
        decision="pending",
        reason=analysis.confidence_reasoning,
        execution_time_ms=int((time.monotonic() - t0) * 1000),
    ))
    return {"analysis": analysis}


async def node_route(state: ReviewState) -> dict:
    console.print("[cyan]-> route[/cyan]")
    t0 = time.monotonic()
    confidence = state["analysis"].confidence
    if confidence >= AUTO_APPROVE_THRESHOLD:
        decision = "auto_approve"
    elif confidence < ESCALATE_THRESHOLD:
        decision = "escalate"
    else:
        decision = "human_approval"
    console.print(f"  [green]ok[/green] decision=[bold]{decision}[/bold] (confidence={confidence:.0%})")
    audit_decision = {"auto_approve": "auto", "human_approval": "pending", "escalate": "escalate"}[decision]
    await audit(state, AuditEntry(
        agent_id=AGENT_ID,
        action="route",
        confidence=confidence,
        risk_level=risk_level_for(confidence),
        decision=audit_decision,
        reason=f"Routed to {decision}",
        execution_time_ms=int((time.monotonic() - t0) * 1000),
    ))
    return {"decision": decision}


async def node_human_approval(state: ReviewState) -> dict:
    t0 = time.monotonic()
    analysis = state["analysis"]
    response = interrupt({
        "kind": "approval_request",
        "pr_url": state["pr_url"],
        "confidence": analysis.confidence,
        "confidence_reasoning": analysis.confidence_reasoning,
        "summary": analysis.summary,
        "comments": [comment.model_dump() for comment in analysis.comments],
        "diff_preview": state["pr_diff"][:2000],
    })
    # Nodes restart from the top after an interrupt resumes, so side effects
    # must happen after interrupt() returns to avoid duplicate audit rows.
    await audit(state, AuditEntry(
        agent_id=AGENT_ID,
        action="human_approval",
        confidence=analysis.confidence,
        risk_level=risk_level_for(analysis.confidence),
        decision="pending",
        reason=analysis.confidence_reasoning,
        execution_time_ms=int((time.monotonic() - t0) * 1000),
    ))
    await audit(state, AuditEntry(
        agent_id=AGENT_ID,
        action="human_approval",
        confidence=analysis.confidence,
        risk_level=risk_level_for(analysis.confidence),
        reviewer_id=os.environ.get("GITHUB_USER"),
        decision=response.get("choice", "pending"),
        reason=response.get("feedback") or "Reviewer responded",
        execution_time_ms=int((time.monotonic() - t0) * 1000),
    ))
    return {"human_choice": response.get("choice"), "human_feedback": response.get("feedback")}


def _render_comment_body(state: ReviewState) -> str:
    analysis = state["analysis"]
    lines = [f"### Automated review (confidence {analysis.confidence:.0%})", "", analysis.summary, ""]
    for comment in analysis.comments:
        lines.append(f"- **[{comment.severity}]** `{comment.file}:{comment.line or '?'}` - {comment.body}")
    if state.get("human_feedback"):
        lines.append(f"\n_Reviewer note: {state['human_feedback']}_")
    if state.get("escalation_answers"):
        lines.append("\n_Reviewer answered escalation questions:_")
        for question, answer in state["escalation_answers"].items():
            lines.append(f"> **{question}** {answer}")
    return "\n".join(lines)


def _post(state: ReviewState) -> str:
    try:
        post_review_comment(state["pr_url"], _render_comment_body(state))
        console.print(f"  [green]ok[/green] posted comment to {state['pr_url']}")
        return "committed"
    except Exception as exc:
        console.print(f"  [red]x[/red] post failed: {exc}")
        return "commit_failed"


async def node_commit(state: ReviewState) -> dict:
    console.print("[cyan]-> commit[/cyan]")
    t0 = time.monotonic()
    if state.get("escalation_answers") or state.get("human_choice") == "approve":
        action = _post(state)
    else:
        console.print(f"  [yellow].[/yellow] skipping comment (choice={state.get('human_choice')})")
        action = "rejected"
    analysis = state["analysis"]
    await audit(state, AuditEntry(
        agent_id=AGENT_ID,
        action="commit",
        confidence=analysis.confidence,
        risk_level=risk_level_for(analysis.confidence),
        reviewer_id=os.environ.get("GITHUB_USER") if state.get("human_choice") or state.get("escalation_answers") else None,
        decision="approve" if action == "committed" else "reject",
        reason=action,
        execution_time_ms=int((time.monotonic() - t0) * 1000),
    ))
    return {"final_action": action}


async def node_auto_approve(state: ReviewState) -> dict:
    console.print("[cyan]-> auto_approve[/cyan]  [dim]high confidence - posting directly[/dim]")
    t0 = time.monotonic()
    analysis = state["analysis"]
    action = _post(state)
    await audit(state, AuditEntry(
        agent_id=AGENT_ID,
        action="auto_approve",
        confidence=analysis.confidence,
        risk_level=risk_level_for(analysis.confidence),
        decision="auto",
        reason=action,
        execution_time_ms=int((time.monotonic() - t0) * 1000),
    ))
    return {"final_action": f"auto_{action}"}


async def node_escalate(state: ReviewState) -> dict:
    t0 = time.monotonic()
    analysis = state["analysis"]
    questions = analysis.escalation_questions or ["What is the intent of this PR?"]
    answers = interrupt({
        "kind": "escalation",
        "pr_url": state["pr_url"],
        "confidence": analysis.confidence,
        "confidence_reasoning": analysis.confidence_reasoning,
        "summary": analysis.summary,
        "risk_factors": analysis.risk_factors,
        "questions": questions,
    })
    await audit(state, AuditEntry(
        agent_id=AGENT_ID,
        action="escalate",
        confidence=analysis.confidence,
        risk_level=risk_level_for(analysis.confidence),
        decision="escalate",
        reason=analysis.confidence_reasoning,
        execution_time_ms=int((time.monotonic() - t0) * 1000),
    ))
    await audit(state, AuditEntry(
        agent_id=AGENT_ID,
        action="escalate",
        confidence=analysis.confidence,
        risk_level=risk_level_for(analysis.confidence),
        reviewer_id=os.environ.get("GITHUB_USER"),
        decision="approve",
        reason=f"Answered {len(answers)} escalation question(s)",
        execution_time_ms=int((time.monotonic() - t0) * 1000),
    ))
    return {"escalation_answers": answers}


async def node_synthesize(state: ReviewState) -> dict:
    console.print("[cyan]-> synthesize[/cyan]")
    t0 = time.monotonic()
    qa = "\n".join(f"Q: {q}\nA: {a}" for q, a in (state.get("escalation_answers") or {}).items())
    llm = get_llm().with_structured_output(PRAnalysis)
    with console.status("[dim]LLM refining review with reviewer answers...[/dim]"):
        refined = await llm.ainvoke([
            {"role": "system", "content": "Refine review with reviewer answers."},
            {"role": "user", "content": f"Diff:\n{state['pr_diff']}\n\nQ&A:\n{qa}"},
        ])
    console.print(f"  [green]ok[/green] refined confidence={refined.confidence:.0%}")
    await audit(state, AuditEntry(
        agent_id=AGENT_ID,
        action="synthesize",
        confidence=refined.confidence,
        risk_level=risk_level_for(refined.confidence),
        decision="pending",
        reason=refined.confidence_reasoning,
        execution_time_ms=int((time.monotonic() - t0) * 1000),
    ))
    return {"analysis": refined}


def build_graph(checkpointer):
    graph = StateGraph(ReviewState)
    for name, fn in [
        ("fetch_pr", node_fetch_pr),
        ("analyze", node_analyze),
        ("route", node_route),
        ("auto_approve", node_auto_approve),
        ("human_approval", node_human_approval),
        ("commit", node_commit),
        ("escalate", node_escalate),
        ("synthesize", node_synthesize),
    ]:
        graph.add_node(name, fn)
    graph.add_edge(START, "fetch_pr")
    graph.add_edge("fetch_pr", "analyze")
    graph.add_edge("analyze", "route")
    graph.add_conditional_edges(
        "route",
        lambda s: s["decision"],
        {"auto_approve": "auto_approve", "human_approval": "human_approval", "escalate": "escalate"},
    )
    graph.add_edge("auto_approve", END)
    graph.add_edge("human_approval", "commit")
    graph.add_edge("commit", END)
    graph.add_edge("escalate", "synthesize")
    graph.add_edge("synthesize", "commit")
    return graph.compile(checkpointer=checkpointer)


def handle_interrupt(payload: dict) -> dict:
    kind = payload["kind"]
    if kind == "approval_request":
        console.print(Panel.fit(payload["summary"], title=f"conf={payload['confidence']:.0%}", border_style="green"))
        choice = console.input("approve/reject/edit? ").strip().lower()
        return {"choice": choice, "feedback": console.input("Feedback: ").strip()}
    return {question: console.input(f"Q: {question}\nA: ").strip() for question in payload["questions"]}


async def run(pr_url: str, thread_id: str | None):
    thread_id = thread_id or str(uuid.uuid4())
    console.rule("[bold]Exercise 4 - SQLite audit trail[/bold]")
    console.print(f"[dim]PR: {pr_url}[/dim]")
    console.print(f"[dim]thread_id = {thread_id}[/dim]\n")
    async with AsyncSqliteSaver.from_conn_string(db_path()) as checkpointer:
        await checkpointer.setup()
        app = build_graph(checkpointer)
        cfg = {"configurable": {"thread_id": thread_id}}
        result = await app.ainvoke({"pr_url": pr_url, "thread_id": thread_id}, cfg)
        while "__interrupt__" in result:
            payload = result["__interrupt__"][0].value
            result = await app.ainvoke(Command(resume=handle_interrupt(payload)), cfg)
        console.rule("Final")
        console.print(f"final_action = {result.get('final_action')}")
        console.print(f"\n[dim]Replay:[/dim] uv run python -m audit.replay --thread {thread_id}")


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--pr", required=True)
    parser.add_argument("--thread", help="Resume an existing thread")
    args = parser.parse_args()
    asyncio.run(run(args.pr, args.thread))


if __name__ == "__main__":
    main()
