"""Old package name, kept ONLY so the hash-pinned holdout scorer (evaluation/goldkit/score_answer_set.py) can still
import `dps_v2.engine.<module>`. New code must import `dps`. Remove when HOLDOUT.lock is re-pinned.
"""

import importlib
import importlib.abc
import importlib.util
import sys

_MAP = {
    "dps_v2.cts": "dps.cts",
    "dps_v2.cts.bridge": "dps.cts.bridge",
    "dps_v2.cts.client": "dps.cts.client",
    "dps_v2.cts.payload": "dps.cts.payload",
    "dps_v2.engine": "",
    "dps_v2.engine.amendments": "dps.extraction.amendments",
    "dps_v2.engine.cascade": "dps.extraction.cascade",
    "dps_v2.engine.catalogue": "dps.extraction.catalogue",
    "dps_v2.engine.cert_ocr": "dps.parsing.ocr_certificate",
    "dps_v2.engine.certificate": "dps.extraction.certificate",
    "dps_v2.engine.clause_cache": "dps.extraction.clause_cache",
    "dps_v2.engine.extractor": "dps.extraction.extractor",
    "dps_v2.engine.fastpass": "dps.extraction.fast_pass",
    "dps_v2.engine.fastpath_det": "dps.extraction.deterministic",
    "dps_v2.engine.financials": "dps.extraction.financials",
    "dps_v2.engine.gates": "dps.rules.gates",
    "dps_v2.engine.governs": "dps.rules.governs",
    "dps_v2.engine.inverse": "dps.rules.inverse",
    "dps_v2.engine.metrics": "dps.values.metrics",
    "dps_v2.engine.numbers": "dps.values.numbers",
    "dps_v2.engine.okf_graph": "dps.export.okf_graph",
    "dps_v2.engine.parser_daemon": "dps.parsing.parser_pool",
    "dps_v2.engine.parser_hybrid": "dps.parsing.hybrid_parser",
    "dps_v2.engine.pdflock": "dps.parsing.pdf_lock",
    "dps_v2.engine.periods": "dps.values.periods",
    "dps_v2.engine.planner": "dps.pipeline.planner",
    "dps_v2.engine.preflight": "dps.pipeline.preflight",
    "dps_v2.engine.privacy": "dps.rules.privacy",
    "dps_v2.engine.reconcile": "dps.rules.reconcile",
    "dps_v2.engine.redline": "dps.parsing.redline",
    "dps_v2.engine.resolver": "dps.rules.resolver",
    "dps_v2.engine.routing": "dps.pipeline.routing",
    "dps_v2.engine.run_doc": "dps.pipeline.run_document",
    "dps_v2.engine.run_full": "dps.pipeline.run_agreement",
    "dps_v2.engine.run_scan2": "dps.pipeline.run_scanned",
    "dps_v2.engine.schedules": "dps.parsing.schedules",
    "dps_v2.engine.structure": "dps.parsing.structure",
    "dps_v2.engine.tables": "dps.parsing.tables",
    "dps_v2.engine.vision": "dps.parsing.vision",
    "dps_v2.engine.wire": "dps.export.wire",
    "dps_v2.env": "dps.config",
    "dps_v2.service": "dps.service",
    "dps_v2.service.api": "dps.service.api",
    "dps_v2.service.changes": "dps.service.changes",
    "dps_v2.service.db": "dps.service.db",
    "dps_v2.service.fact_utils": "dps.service.facts",
    "dps_v2.service.ratelimit": "dps.service.rate_limit",
    "dps_v2.service.repo": "dps.service.repo",
    "dps_v2.service.worker": "dps.service.worker",
    "dps_v2.telemetry": "dps.observability.telemetry",
    "dps_v2.tracing": "dps.observability.tracing",
}


class _Alias(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith("dps_v2.") and fullname in _MAP:
            return importlib.util.spec_from_loader(fullname, self, is_package=fullname.count(".") == 1)
        return None

    def create_module(self, spec):
        return importlib.import_module(_MAP[spec.name]) if _MAP[spec.name] else None

    def exec_module(self, module):
        pass  # the import system already stored the real module under the old name


sys.meta_path.insert(0, _Alias())
