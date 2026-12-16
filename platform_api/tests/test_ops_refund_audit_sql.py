"""Regression guards for the ops refund audits' refund-key matching.

The worker's failed-submit refund path writes ``v3_refund_music`` keyed on the
debit row id (``credit_transactions.id``), not on the task/song reference.
Every audit and refund tool must recognise that key or it will report (or
worse, refund again) a charge that was already settled.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

from platform_api.services import refund_audit_service

ROOT = Path(__file__).resolve().parents[2]


def _load_ops_script(name: str) -> ModuleType:
    path = ROOT / "scripts" / "ops" / name
    spec = importlib.util.spec_from_file_location(f"_ops_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_failed_refund_audit_counts_debit_keyed_refund_as_settled() -> None:
    sql = _load_ops_script("audit_failed_music_refunds.py").SQL
    assert "r.ref_id = ct.id::text" in sql
    assert "AS direct_refunds" in sql
    assert "a.direct_refunds" in sql


def test_refund_failed_tool_skips_debit_keyed_refund() -> None:
    sql = _load_ops_script("refund_failed_music_charges.py").SQL
    assert "r.ref_id = ct.id::text" in sql
    assert "r.ref_id = ('orphan:' || ct.id::text)" in sql


def test_orphan_audit_and_refund_tools_match_debit_keyed_refund() -> None:
    audit_sql = _load_ops_script("audit_orphan_music_charges.py").SQL
    refund_sql = _load_ops_script("refund_orphan_music_charges.py").SQL
    for sql in (audit_sql, refund_sql):
        assert "r.ref_id = d.id::text" in sql
        assert "r.ref_id = ('orphan:' || d.id::text)" in sql
    # Direction check: real ledger refunds use direction='refund', not 'credit'.
    assert "r.direction = 'credit'" not in refund_sql
    assert "r.direction = 'refund'" in refund_sql
    # Same task match as the audit: desktop debits key on the batch song id.
    assert "t.id::text = d.ref_id OR t.song_id::text = d.ref_id" in refund_sql


def test_unkeyed_audit_and_service_match_debit_keyed_refund() -> None:
    audit_sql = _load_ops_script("audit_unkeyed_music_charges.py").SQL
    for sql in (audit_sql, refund_audit_service.SQL, refund_audit_service.REFUND_SQL):
        assert "r.ref_id = d.id::text" in sql
        assert "r.ref_id = ('orphan:' || d.id::text)" in sql
