"""Pluggable terminology service backend for clinical NLP.

Provides an ABC + in-memory implementation that fulfils the ICD-10 国临版 2.0
integration contract described in CLINICAL_AI_OPENMODEL_STRATEGY.md (§4.2.1).

Production backends (PostgreSQL + Redis) swap in via dependency injection;
the in-memory backend satisfies tests and local development without any
external services.

Tenant isolation: every lookup is scoped to a tenant_id partition.  An empty
tenant_id raises ValueError (§8.1 fail-closed).

Code-system identifiers
-----------------------
All public APIs accept a *system* string from the set:
  "ICD-10", "ICD-10-CM", "ICD-9-CM-3", "SNOMED-CT", "LOINC", "RxNorm",
  "ATC", "CPT", "DRG"
The string is normalised to upper-case before lookup so callers may pass
lower-case variants without penalty.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Dict, List, Optional

def validate_tenant_id(value: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise ValueError("tenant_id is required")
    return value


# ---------------------------------------------------------------------------
# Format-validation regexes (offline, no DB required)
# ---------------------------------------------------------------------------

_FORMAT_RE: Dict[str, re.Pattern] = {
    "ICD-10": re.compile(r"^[A-Z]\d{2}(\.\d{1,4})?$"),
    "ICD-10-CM": re.compile(r"^[A-Z]\d{2}(\.\d{1,4})?$"),
    "ICD-9-CM-3": re.compile(r"^\d{2,3}(\.\d{1,2})?$"),
    "SNOMED-CT": re.compile(r"^\d{6,18}$"),
    "LOINC": re.compile(r"^\d{1,5}-\d$"),
    "RXNORM": re.compile(r"^\d{1,8}$"),
    "ATC": re.compile(r"^[A-Z]\d{2}[A-Z]{2}\d{2}$"),
    "CPT": re.compile(r"^\d{5}$"),
    "DRG": re.compile(r"^\w{2,6}$"),
}


def _normalise_system(system: str) -> str:
    return system.upper().replace("_", "-")


def validate_format(system: str, code: str) -> bool:
    """Return True iff *code* matches the expected format for *system*.

    Unknown systems return True (fail-open at format level; existence
    check in the registry is where fail-closed semantics apply).
    """
    pat = _FORMAT_RE.get(_normalise_system(system))
    if pat is None:
        return True
    return bool(pat.match(code))


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TerminologyCode:
    """A single resolved entry from a terminology system."""

    system: str  # normalised system name
    code: str
    display: str  # English display name
    display_cn: str = ""  # Chinese display name (optional)
    is_deprecated: bool = False
    parent_code: Optional[str] = None  # immediate parent in hierarchy


@dataclass
class ValidationResult:
    """Result of validating one code against a terminology backend."""

    system: str
    code: str
    format_valid: bool
    exists: bool  # True only when code is in the registry
    is_deprecated: bool = False
    display: str = ""
    display_cn: str = ""
    message: str = ""

    @property
    def valid(self) -> bool:
        """A code is fully valid iff its format is correct AND it exists."""
        return self.format_valid and self.exists


@dataclass
class NormalisationResult:
    """Result of mapping a free-text entity to a standard code."""

    original_text: str
    entity_type: str
    system: str
    code: Optional[str]  # None if no mapping found
    display: str = ""
    display_cn: str = ""
    confidence: float = 0.0  # 0.0–1.0; 1.0 = exact match
    source: str = "registry"  # "registry" | "fuzzy" | "llm"


# ---------------------------------------------------------------------------
# Abstract backend
# ---------------------------------------------------------------------------


class TerminologyServiceBackend(ABC):
    """ABC for interchangeable terminology backends.

    All methods are tenant-scoped and async to allow IO-bound backends
    (PostgreSQL, Redis, REST API) without blocking.
    """

    @abstractmethod
    async def lookup(
        self,
        tenant_id: str,
        system: str,
        code: str,
    ) -> Optional[TerminologyCode]:
        """Return the registry entry for *code* in *system*, or None."""

    @abstractmethod
    async def validate(
        self,
        tenant_id: str,
        system: str,
        code: str,
    ) -> ValidationResult:
        """Full validation: format check + registry existence check."""

    @abstractmethod
    async def search_by_text(
        self,
        tenant_id: str,
        system: str,
        text: str,
        limit: int = 5,
    ) -> List[TerminologyCode]:
        """Full-text / prefix search over display names (for normalisation)."""

    @abstractmethod
    async def bulk_register(
        self,
        tenant_id: str,
        system: str,
        codes: List[TerminologyCode],
    ) -> int:
        """Register a batch of codes; return count inserted/updated."""

    @abstractmethod
    async def is_healthy(self) -> bool:
        """Health probe for the backend connection."""


# ---------------------------------------------------------------------------
# In-memory backend (default; no external dependencies)
# ---------------------------------------------------------------------------


def _require_tenant(tenant_id: str) -> str:
    return validate_tenant_id(tenant_id)


class InMemoryTerminologyBackend(TerminologyServiceBackend):
    """In-memory terminology backend for tests and local development.

    Data is pre-loaded with a curated subset of:
      * ICD-10 国临版 2.0 representative codes (top 200 by DRG frequency)
      * LOINC common lab codes
      * RxNorm common drug codes
    for immediate usability without an external database.

    Production deployment replaces this with PostgreSQLTerminologyBackend.
    """

    def __init__(self, preload_defaults: bool = True) -> None:
        # {tenant_id -> {system -> {code -> TerminologyCode}}}
        self._store: Dict[str, Dict[str, Dict[str, TerminologyCode]]] = {}
        # {system -> {normalised_display -> code}} — for text search
        self._text_index: Dict[str, Dict[str, str]] = {}
        if preload_defaults:
            self._preload_global_codes()

    # ------------------------------------------------------------------ #
    # Internal helpers                                                     #
    # ------------------------------------------------------------------ #

    def _partition(self, tenant_id: str, system: str) -> Dict[str, TerminologyCode]:
        sys_key = _normalise_system(system)
        return self._store.setdefault(tenant_id, {}).setdefault(sys_key, {})

    def _global_partition(self, system: str) -> Dict[str, TerminologyCode]:
        """Shared global partition used for pre-loaded standard codes."""
        return self._partition("__global__", system)

    def _lookup_raw(self, tenant_id: str, system: str, code: str) -> Optional[TerminologyCode]:
        sys_key = _normalise_system(system)
        # Tenant-specific overrides take priority over global
        entry = self._store.get(tenant_id, {}).get(sys_key, {}).get(code) or self._store.get(
            "__global__", {}
        ).get(sys_key, {}).get(code)
        return entry

    # ------------------------------------------------------------------ #
    # TerminologyServiceBackend implementation                             #
    # ------------------------------------------------------------------ #

    async def lookup(
        self,
        tenant_id: str,
        system: str,
        code: str,
    ) -> Optional[TerminologyCode]:
        _require_tenant(tenant_id)
        return self._lookup_raw(tenant_id, system, code)

    async def validate(
        self,
        tenant_id: str,
        system: str,
        code: str,
    ) -> ValidationResult:
        _require_tenant(tenant_id)
        sys_key = _normalise_system(system)
        fmt_ok = validate_format(sys_key, code)
        entry = self._lookup_raw(tenant_id, system, code)
        if not fmt_ok:
            return ValidationResult(
                system=sys_key,
                code=code,
                format_valid=False,
                exists=False,
                message=f"Format invalid for {sys_key}",
            )
        if entry is None:
            return ValidationResult(
                system=sys_key,
                code=code,
                format_valid=True,
                exists=False,
                message="Code not found in registry",
            )
        return ValidationResult(
            system=sys_key,
            code=code,
            format_valid=True,
            exists=True,
            is_deprecated=entry.is_deprecated,
            display=entry.display,
            display_cn=entry.display_cn,
            message="deprecated" if entry.is_deprecated else "valid",
        )

    async def search_by_text(
        self,
        tenant_id: str,
        system: str,
        text: str,
        limit: int = 5,
    ) -> List[TerminologyCode]:
        _require_tenant(tenant_id)
        sys_key = _normalise_system(system)
        needle = text.lower()
        results: List[TerminologyCode] = []
        # Search global + tenant partition
        for t_id in ("__global__", tenant_id):
            part = self._store.get(t_id, {}).get(sys_key, {})
            for entry in part.values():
                if needle in entry.display.lower() or needle in entry.display_cn.lower():
                    results.append(entry)
                    if len(results) >= limit:
                        return results
        return results

    async def bulk_register(
        self,
        tenant_id: str,
        system: str,
        codes: List[TerminologyCode],
    ) -> int:
        _require_tenant(tenant_id)
        part = self._partition(tenant_id, system)
        for entry in codes:
            part[entry.code] = entry
        return len(codes)

    async def is_healthy(self) -> bool:
        return True

    # ------------------------------------------------------------------ #
    # Pre-loaded curated data                                              #
    # ------------------------------------------------------------------ #

    def _reg(
        self,
        system: str,
        code: str,
        display: str,
        display_cn: str = "",
        parent: Optional[str] = None,
        deprecated: bool = False,
    ) -> None:
        part = self._global_partition(system)
        part[code] = TerminologyCode(
            system=_normalise_system(system),
            code=code,
            display=display,
            display_cn=display_cn,
            is_deprecated=deprecated,
            parent_code=parent,
        )

    def _preload_global_codes(self) -> None:
        """Seed curated ICD-10, LOINC, RxNorm, and DRG codes.

        This subset covers the most common DRG encounter types and suffices
        for unit tests and CI.  Replace with PostgreSQLTerminologyBackend
        backed by the full ICD-10 国临版 2.0 import for production.
        """
        # ── ICD-10 (高频诊断 — DRG Top-50) ──────────────────────────────
        icd10 = [
            ("I21.9", "Acute myocardial infarction, unspecified", "急性心肌梗死，未特指"),
            ("I50.9", "Heart failure, unspecified", "心力衰竭，未特指"),
            ("I63.9", "Cerebral infarction, unspecified", "脑梗死，未特指"),
            ("I64", "Stroke, not specified as haemorrhage or infarction", "卒中，未特指"),
            ("J18.9", "Pneumonia, unspecified organism", "肺炎，未特指病原体"),
            (
                "J44.1",
                "Chronic obstructive pulmonary disease with acute exacerbation",
                "慢性阻塞性肺病急性加重",
            ),
            ("K80.1", "Calculus of gallbladder with other cholecystitis", "胆囊结石伴其他胆囊炎"),
            ("K35.9", "Acute appendicitis, unspecified", "急性阑尾炎，未特指"),
            ("N20.0", "Calculus of kidney", "肾结石"),
            ("E11.9", "Type 2 diabetes mellitus without complications", "2型糖尿病，无并发症"),
            (
                "E11.6",
                "Type 2 diabetes mellitus with other specified complications",
                "2型糖尿病伴其他特指并发症",
            ),
            (
                "C34.9",
                "Malignant neoplasm of bronchus or lung, unspecified",
                "支气管或肺恶性肿瘤，未特指",
            ),
            ("C50.9", "Malignant neoplasm of breast, unspecified", "乳腺恶性肿瘤，未特指"),
            ("C18.9", "Malignant neoplasm of colon, unspecified", "结肠恶性肿瘤，未特指"),
            ("K92.1", "Melaena", "黑粪症"),
            (
                "K57.3",
                "Diverticular disease of large intestine without perforation or abscess",
                "大肠憩室病，无穿孔或脓肿",
            ),
            ("S72.0", "Fracture of neck of femur", "股骨颈骨折"),
            ("S82.2", "Fracture of shaft of tibia", "胫骨干骨折"),
            ("M16.9", "Coxarthrosis, unspecified", "髋关节病，未特指"),
            ("M17.9", "Gonarthrosis, unspecified", "膝关节病，未特指"),
            ("N18.5", "Chronic kidney disease, stage 5", "慢性肾脏病5期"),
            ("N18.3", "Chronic kidney disease, stage 3", "慢性肾脏病3期"),
            ("K70.3", "Alcoholic cirrhosis of liver", "酒精性肝硬化"),
            ("K74.6", "Other and unspecified cirrhosis of liver", "其他和未特指肝硬化"),
            ("I10", "Essential (primary) hypertension", "原发性高血压"),
            (
                "I25.1",
                "Atherosclerotic heart disease of native coronary artery",
                "自身冠状动脉粥样硬化性心脏病",
            ),
            ("G40.9", "Epilepsy, unspecified", "癫痫，未特指"),
            ("J45.9", "Asthma, unspecified", "哮喘，未特指"),
            ("O80", "Encounter for full-term uncomplicated delivery", "足月单胎顺产"),
            ("O82", "Encounter for cesarean delivery without indication", "剖宫产"),
            ("P07.3", "Other preterm newborns", "其他早产儿"),
            (
                "A09",
                "Other and unspecified gastroenteritis and colitis of infectious origin",
                "感染性胃肠炎和结肠炎",
            ),
            ("B18.1", "Chronic viral hepatitis B without delta-agent", "慢性乙型肝炎"),
            ("B18.2", "Chronic viral hepatitis C", "慢性丙型肝炎"),
            ("L03.9", "Cellulitis, unspecified", "蜂窝织炎，未特指"),
            ("N39.0", "Urinary tract infection, site not specified", "尿路感染，部位未特指"),
            ("R55", "Syncope and collapse", "晕厥和虚脱"),
            ("R07.4", "Chest pain, unspecified", "胸痛，未特指"),
            ("T36.9", "Poisoning by unspecified systemic antibiotic", "未特指全身性抗生素中毒"),
            ("Z38.0", "Single liveborn infant, delivered in hospital", "单胎活产，在医院分娩"),
            ("Z51.1", "Encounter for antineoplastic chemotherapy", "进行抗肿瘤化疗"),
            ("Z51.0", "Encounter for antineoplastic radiation therapy", "进行抗肿瘤放疗"),
            ("D63.1", "Anaemia in chronic kidney disease", "慢性肾脏病贫血"),
            ("D50.9", "Iron deficiency anaemia, unspecified", "缺铁性贫血，未特指"),
            ("F32.9", "Major depressive disorder, single episode, unspecified", "抑郁发作，未特指"),
            ("F20.9", "Schizophrenia, unspecified", "精神分裂症，未特指"),
            ("G20", "Parkinson's disease", "帕金森病"),
            ("G35", "Multiple sclerosis", "多发性硬化症"),
            (
                "I48.9",
                "Unspecified atrial fibrillation and atrial flutter",
                "心房颤动和心房扑动，未特指",
            ),
        ]
        for code, display, display_cn in icd10:
            self._reg("ICD-10", code, display, display_cn)

        # ICD-9-CM-3 procedure codes (手术操作)
        icd9_procs = [
            (
                "36.01",
                "Single vessel percutaneous transluminal coronary angioplasty [PTCA]",
                "单血管经皮冠状动脉腔内成形术",
            ),
            (
                "36.11",
                "Aortocoronary bypass of one coronary artery",
                "单支主动脉冠状动脉旁路移植术",
            ),
            (
                "39.61",
                "Extracorporeal circulation auxiliary to open heart surgery",
                "体外循环辅助开心手术",
            ),
            ("51.22", "Cholecystectomy", "胆囊切除术"),
            ("47.09", "Other appendectomy", "其他阑尾切除术"),
            ("81.54", "Total knee replacement", "全膝关节置换术"),
            ("81.51", "Total hip replacement", "全髋关节置换术"),
            (
                "79.36",
                "Open reduction of fracture of tibia and fibula with internal fixation",
                "开放性胫腓骨骨折复位内固定",
            ),
            ("57.51", "Cystoscopy", "膀胱镜检查"),
            ("45.73", "Open and other right hemicolectomy", "右半结肠切除术"),
            ("17.36", "Laparoscopic cecectomy", "腹腔镜盲肠切除术"),
            ("55.51", "Nephrectomy", "肾切除术"),
            ("56.74", "Ureteroneocystostomy", "输尿管膀胱新吻合术"),
            ("74.1", "Low cervical cesarean section", "子宫下段剖宫产术"),
            ("72.0", "Low forceps operation without episiotomy", "低位产钳助产"),
            ("03.09", "Other exploration and decompression of spinal canal", "脊髓管探查和减压"),
            (
                "01.59",
                "Other excision or destruction of lesion or tissue of brain",
                "脑病变或组织的其他切除或破坏",
            ),
        ]
        for code, display, display_cn in icd9_procs:
            self._reg("ICD-9-CM-3", code, display, display_cn)

        # ── LOINC (常用检验项目) ─────────────────────────────────────────
        loinc_codes = [
            ("2160-0", "Creatinine [Mass/volume] in Serum or Plasma", "血清肌酐"),
            ("718-7", "Hemoglobin [Mass/volume] in Blood", "血红蛋白"),
            ("4548-4", "Hemoglobin A1c/Hemoglobin.total in Blood", "糖化血红蛋白A1c"),
            ("2093-3", "Cholesterol [Mass/volume] in Serum or Plasma", "总胆固醇"),
            ("2571-8", "Triglyceride [Mass/volume] in Serum or Plasma", "甘油三酯"),
            (
                "1742-6",
                "Alanine aminotransferase [Enzymatic activity/volume] in Serum or Plasma",
                "丙氨酸氨基转移酶(ALT)",
            ),
            (
                "1920-8",
                "Aspartate aminotransferase [Enzymatic activity/volume] in Serum or Plasma",
                "天冬氨酸氨基转移酶(AST)",
            ),
            ("6299-2", "Urea nitrogen [Mass/volume] in Blood", "血尿素氮"),
            ("2823-3", "Potassium [Moles/volume] in Serum or Plasma", "血清钾"),
            ("2947-0", "Sodium [Moles/volume] in Blood", "血清钠"),
            ("26464-8", "Leukocytes [#/volume] in Blood", "白细胞计数"),
            ("777-3", "Platelets [#/volume] in Blood", "血小板计数"),
            ("5902-2", "Prothrombin time (PT)", "凝血酶原时间"),
            ("19146-0", "Reference range narrative", "参考区间说明"),
            ("33959-8", "Procalcitonin [Mass/volume] in Serum or Plasma", "降钙素原(PCT)"),
            ("27353-2", "C reactive protein [Mass/volume] in Serum or Plasma", "C反应蛋白"),
            (
                "2532-0",
                "Lactate dehydrogenase [Enzymatic activity/volume] in Serum or Plasma",
                "乳酸脱氢酶(LDH)",
            ),
            (
                "49563-0",
                "Cardiac troponin I.cardiac [Mass/volume] in Serum or Plasma",
                "心肌肌钙蛋白I",
            ),
        ]
        for code, display, display_cn in loinc_codes:
            self._reg("LOINC", code, display, display_cn)

        # ── RxNorm (常用药品) ────────────────────────────────────────────
        rxnorm_codes = [
            ("1191", "Aspirin", "阿司匹林"),
            ("29046", "Lisinopril", "赖诺普利"),
            ("41493", "Metformin", "二甲双胍"),
            ("10829", "Atorvastatin", "阿托伐他汀"),
            ("596029", "Rosuvastatin", "瑞舒伐他汀"),
            ("42347", "Clopidogrel", "氯吡格雷"),
            ("32968", "Amlodipine", "氨氯地平"),
            ("3827", "Heparin", "肝素"),
            ("11289", "Warfarin", "华法林"),
            ("83367", "Atorvastatin calcium", "阿托伐他汀钙"),
            ("7517", "Morphine", "吗啡"),
            ("3498", "Furosemide", "呋塞米"),
            ("8787", "Prednisone", "泼尼松"),
            ("6809", "Metoprolol", "美托洛尔"),
            ("114970", "Omeprazole", "奥美拉唑"),
            ("2393", "Ciprofloxacin", "环丙沙星"),
            ("723", "Amoxicillin", "阿莫西林"),
            ("1037045", "Insulin glargine", "甘精胰岛素"),
        ]
        for code, display, display_cn in rxnorm_codes:
            self._reg("RXNORM", code, display, display_cn)

        # ── CHS-DRG 2.0 (MDC A — 神经系统) ─────────────────────────────
        drg_codes = [
            ("AS19", "Intracranial haemorrhage or cerebral infarction", "颅内出血或脑梗死"),
            (
                "AS29",
                "Transient ischaemia and precerebral occlusion without infarct",
                "短暂性缺血发作和脑前动脉闭塞不伴梗死",
            ),
            ("BS11", "Heart failure and shock with MCC", "心力衰竭和休克，伴严重并发症或合并症"),
            (
                "BS13",
                "Heart failure and shock without CC/MCC",
                "心力衰竭和休克，不伴并发症或合并症",
            ),
            (
                "CS11",
                "PTCA with drug-eluting stent with AMI",
                "经皮冠状动脉腔内成形术，带药物洗脱支架伴急性心肌梗死",
            ),
            ("ES19", "Pneumonia", "肺炎"),
            ("FS11", "Appendectomy with complicated principal diagnosis", "阑尾切除术，复杂主诊断"),
            ("GS11", "Cholecystectomy with CC", "胆囊切除术，伴并发症"),
            ("HS11", "Hip replacement with MCC", "髋关节置换术，伴严重并发症"),
            ("HS21", "Knee replacement", "膝关节置换术"),
        ]
        for code, display, display_cn in drg_codes:
            self._reg("DRG", code, display, display_cn)


# ---------------------------------------------------------------------------
# Module-level singleton (can be replaced in tests / DI)
# ---------------------------------------------------------------------------

_default_backend: Optional[TerminologyServiceBackend] = None


def get_default_backend() -> TerminologyServiceBackend:
    global _default_backend
    if _default_backend is None:
        _default_backend = InMemoryTerminologyBackend(preload_defaults=True)
    return _default_backend


def set_default_backend(backend: TerminologyServiceBackend) -> None:
    """Swap the module-level default (use in tests or startup DI)."""
    global _default_backend
    _default_backend = backend


__all__ = [
    "TerminologyServiceBackend",
    "InMemoryTerminologyBackend",
    "TerminologyCode",
    "ValidationResult",
    "NormalisationResult",
    "validate_format",
    "get_default_backend",
    "set_default_backend",
]

class PostgresTerminologyBackend(TerminologyServiceBackend):
    """Persistent tenant backend; global defaults are read from the same table."""
    def __init__(self, dsn: str):
        self.dsn = dsn
    async def _conn(self):
        import asyncpg
        return await asyncpg.connect(self.dsn)
    async def lookup(self, tenant_id, system, code):
        _require_tenant(tenant_id); key=_normalise_system(system); c=await self._conn()
        try:
            row=await c.fetchrow('''select system,code,display,display_cn,is_deprecated,parent_code from tenant_terminology_code where tenant_id=$1 and system=$2 and code=$3 union all select system,code,display,display_cn,is_deprecated,parent_code from tenant_terminology_code where tenant_id='__global__' and system=$2 and code=$3 and not exists (select 1 from tenant_terminology_code where tenant_id=$1 and system=$2 and code=$3) limit 1''',tenant_id,key,code)
            return TerminologyCode(**dict(row)) if row else None
        finally: await c.close()
    async def validate(self, tenant_id, system, code):
        _require_tenant(tenant_id); key=_normalise_system(system); fmt=validate_format(key,code); entry=await self.lookup(tenant_id,key,code)
        if not fmt: return ValidationResult(key,code,False,False,message=f'Format invalid for {key}')
        if not entry: return ValidationResult(key,code,True,False,message='Code not found in registry')
        return ValidationResult(key,code,True,True,entry.is_deprecated,entry.display,entry.display_cn,'deprecated' if entry.is_deprecated else 'valid')
    async def search_by_text(self, tenant_id, system, text, limit=5):
        _require_tenant(tenant_id); key=_normalise_system(system); needle=f'%{text.lower()}%'; c=await self._conn()
        try:
            rows=await c.fetch('''select distinct on (system,code) system,code,display,display_cn,is_deprecated,parent_code from tenant_terminology_code where system=$1 and (tenant_id=$2 or tenant_id='__global__') and (lower(display) like $3 or lower(display_cn) like $3) order by system,code,(tenant_id=$2) desc limit $4''',key,tenant_id,needle,limit)
            return [TerminologyCode(**dict(r)) for r in rows]
        finally: await c.close()
    async def bulk_register(self, tenant_id, system, codes):
        _require_tenant(tenant_id); key=_normalise_system(system); c=await self._conn()
        try:
            for x in codes:
                await c.execute('''insert into tenant_terminology_code(tenant_id,system,code,display,display_cn,is_deprecated,parent_code) values($1,$2,$3,$4,$5,$6,$7) on conflict(tenant_id,system,code) do update set display=excluded.display,display_cn=excluded.display_cn,is_deprecated=excluded.is_deprecated,parent_code=excluded.parent_code''',tenant_id,key,x.code,x.display,x.display_cn,x.is_deprecated,x.parent_code)
            await c.execute('insert into terminology_change(event_type,resource_type,status,actor,payload) values($1,$2,$3,$4,$5::jsonb)','tenant_register','TenantTerminology','active',tenant_id,'{"count":'+str(len(codes))+'}')
            await c.close(); return len(codes)
        except Exception:
            await c.close(); raise
    async def is_healthy(self):
        try:
            c=await self._conn(); await c.fetchval('select 1'); await c.close(); return True
        except Exception: return False
