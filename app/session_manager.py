"""Per-session isolated coordinator for ordering, concurrency, timeouts, and idempotency."""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any, Callable

from app.contracts import (
    ApiError,
    CompilationError,
    CompiledRuleset,
    NightSessionProtocol,
    RuleCompilerProtocol,
    RuleEvaluatorProtocol,
    make_ack_body,
    strict_json_equal,
)
from app.validator import validate_session_accounts

SessionFactory = Callable[[str, dict[str, Any], CompiledRuleset], NightSessionProtocol]


def _empty_fallback_ruleset(rules_raw: dict[str, Any]) -> CompiledRuleset:
    """Fallback ruleset when SESSION_START rule compilation fails (Rule Language §1.8)."""
    default = rules_raw["default"]
    return CompiledRuleset(
        version=rules_raw["version"],
        default_decision=default["decision"],
        default_reason=default["reason"],
        rules=[],
        referenced_facts=set(),
    )


class SessionCoordinator:
    """Manages ordering, gap timeout, serialization, and idempotency for one session_id."""

    def __init__(
        self,
        session_id: str,
        config: dict[str, Any],
        compiler: RuleCompilerProtocol,
        evaluator: RuleEvaluatorProtocol,
        session_factory: SessionFactory,
    ) -> None:
        self.session_id = session_id
        self.config = config
        self.compiler = compiler
        self.evaluator = evaluator
        self.session_factory = session_factory

        self.account_ids: frozenset[str] = frozenset(
            acc["account_id"] for acc in config["accounts"]
        )
        self.gap_timeout_s: float = max(0.0, config["gap_timeout_ms"] / 1000.0)

        self._lock = asyncio.Lock()
        self._next_expected_seq: int = 1
        self._completed: dict[int, tuple[dict[str, Any], int, dict[str, Any]]] = {}
        self._in_flight: dict[
            int,
            tuple[dict[str, Any], asyncio.Future[tuple[int, dict[str, Any]]], float],
        ] = {}
        self._processing_seq: int | None = None
        self._runner_task: asyncio.Task[None] | None = None
        self._gap_task: asyncio.Task[None] | None = None
        self._gap_target_seq: int | None = None
        self._session_state: NightSessionProtocol | None = None

    async def submit(self, event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Accept a validated event, order it within the night, and return (status, body)."""
        fut: asyncio.Future[tuple[int, dict[str, Any]]] | None = None

        async with self._lock:
            # Check UNKNOWN_ACCOUNT against immutable config.accounts without taking a seq turn.
            validate_session_accounts(event, self.account_ids)

            seq = event["seq"]
            if seq in self._completed:
                stored_payload, status, body = self._completed[seq]
                if not strict_json_equal(event, stored_payload):
                    raise ApiError(409, "PAYLOAD_MISMATCH")
                return status, copy.deepcopy(body)

            if seq in self._in_flight:
                in_flight_payload, existing_fut, _ = self._in_flight[seq]
                if not strict_json_equal(event, in_flight_payload):
                    raise ApiError(409, "PAYLOAD_MISMATCH")
                fut = existing_fut
            else:
                if seq < self._next_expected_seq:
                    raise ApiError(409, "STALE_SEQ")

                loop = asyncio.get_running_loop()
                fut = loop.create_future()
                self._in_flight[seq] = (copy.deepcopy(event), fut, time.monotonic())

                if seq == self._next_expected_seq:
                    self._cancel_gap_timer_locked()

                self._ensure_runner_locked()
                self._sync_gap_timer_locked()

        assert fut is not None
        status, body = await asyncio.shield(fut)
        return status, copy.deepcopy(body)

    def _cancel_gap_timer_locked(self) -> None:
        if self._gap_task is not None and not self._gap_task.done():
            self._gap_task.cancel()
        self._gap_task = None
        self._gap_target_seq = None

    def _ensure_runner_locked(self) -> None:
        if (
            self._runner_task is None or self._runner_task.done()
        ) and self._next_expected_seq in self._in_flight:
            self._runner_task = asyncio.create_task(self._runner())

    def _sync_gap_timer_locked(self) -> None:
        if self._processing_seq is not None:
            return
        if self._next_expected_seq in self._in_flight:
            return
        has_future = any(s > self._next_expected_seq for s in self._in_flight)
        if not has_future:
            self._cancel_gap_timer_locked()
            return
        if (
            self._gap_task is not None
            and not self._gap_task.done()
            and self._gap_target_seq == self._next_expected_seq
        ):
            return
        self._cancel_gap_timer_locked()
        target = self._next_expected_seq
        self._gap_target_seq = target
        self._gap_task = asyncio.create_task(self._gap_timer(target))

    async def _gap_timer(self, target_seq: int) -> None:
        try:
            await asyncio.sleep(self.gap_timeout_s)
        except asyncio.CancelledError:
            return

        async with self._lock:
            if self._gap_target_seq != target_seq:
                return
            self._gap_task = None
            self._gap_target_seq = None
            if self._processing_seq is not None:
                return
            if self._next_expected_seq != target_seq or target_seq in self._in_flight:
                return
            if not self._in_flight:
                return

            # Advance past contiguous dropped seqs up to the lowest buffered event.
            self._next_expected_seq = min(self._in_flight)
            self._ensure_runner_locked()

    async def _runner(self) -> None:
        while True:
            async with self._lock:
                cur_seq = self._next_expected_seq
                entry = self._in_flight.get(cur_seq)
                if entry is None:
                    self._processing_seq = None
                    self._runner_task = None
                    self._sync_gap_timer_locked()
                    return
                event, fut, _ = entry
                self._processing_seq = cur_seq

            try:
                status, body = await self._execute_ordered_event(event)
            except ApiError as exc:
                async with self._lock:
                    self._in_flight.pop(cur_seq, None)
                    self._processing_seq = None
                    if exc.status_code != 400:
                        self._completed[cur_seq] = (event, exc.status_code, exc.to_body())
                        self._next_expected_seq = cur_seq + 1
                    if not fut.done():
                        fut.set_result((exc.status_code, exc.to_body()))
                    if self._next_expected_seq in self._in_flight:
                        self._cancel_gap_timer_locked()
                continue
            except Exception:
                # Guarantee waiters never hang if an unexpected internal error happens.
                status, body = 500, {"error": "INTERNAL_ERROR"}

            async with self._lock:
                self._completed[cur_seq] = (event, status, body)
                self._in_flight.pop(cur_seq, None)
                self._processing_seq = None
                self._next_expected_seq = cur_seq + 1
                if not fut.done():
                    fut.set_result((status, body))
                if self._next_expected_seq in self._in_flight:
                    self._cancel_gap_timer_locked()

    async def _execute_ordered_event(
        self,
        event: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        event_type = event["type"]

        if event_type == "SESSION_START":
            rules_raw = event["config"]["rules"]
            try:
                compiled = await self.compiler.compile_ruleset(rules_raw)
                self._session_state = self.session_factory(
                    self.session_id, self.config, compiled
                )
                return 200, make_ack_body()
            except CompilationError:
                fallback = _empty_fallback_ruleset(rules_raw)
                self._session_state = self.session_factory(
                    self.session_id, self.config, fallback
                )
                return 422, {"error": "COMPILATION_FAILED"}

        assert self._session_state is not None

        if event_type == "RULES_UPDATE":
            try:
                compiled = await self.compiler.compile_ruleset(event["rules"])
            except CompilationError:
                return 422, {"error": "COMPILATION_FAILED"}
            self._session_state.update_ruleset(compiled)
            body = self._session_state.process_event(event, self.evaluator)
            return 200, body

        body = self._session_state.process_event(event, self.evaluator)
        return 200, body


class SessionManager:
    """Registry of isolated Night Watch sessions."""

    def __init__(
        self,
        compiler: RuleCompilerProtocol | None = None,
        evaluator: RuleEvaluatorProtocol | None = None,
        session_factory: SessionFactory | None = None,
    ) -> None:
        self._compiler = compiler
        self._evaluator = evaluator
        self._session_factory = session_factory
        self._sessions: dict[str, SessionCoordinator] = {}
        self._registry_lock = asyncio.Lock()

    def _resolve_dependencies(
        self,
    ) -> tuple[RuleCompilerProtocol, RuleEvaluatorProtocol, SessionFactory]:
        if self._compiler is None:
            from app.rule_compiler import RuleCompiler

            self._compiler = RuleCompiler()
        if self._evaluator is None:
            from app.rule_evaluator import RuleEvaluator

            self._evaluator = RuleEvaluator()
        if self._session_factory is None:
            from app.ledger import NightSessionState

            self._session_factory = NightSessionState
        return self._compiler, self._evaluator, self._session_factory

    async def handle_event(self, event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Route event to its isolated SessionCoordinator or raise UNKNOWN_SESSION."""
        session_id = event["session_id"]
        event_type = event["type"]

        async with self._registry_lock:
            coord = self._sessions.get(session_id)
            if coord is None:
                if event_type != "SESSION_START":
                    raise ApiError(400, "UNKNOWN_SESSION")
                compiler, evaluator, factory = self._resolve_dependencies()
                coord = SessionCoordinator(
                    session_id=session_id,
                    config=event["config"],
                    compiler=compiler,
                    evaluator=evaluator,
                    session_factory=factory,
                )
                self._sessions[session_id] = coord

        return await coord.submit(event)
