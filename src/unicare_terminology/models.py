from dataclasses import dataclass
from enum import Enum
import re
from pydantic import BaseModel, Field
class CodingStatus(str, Enum):
    ACTIVE='active'; RETIRED='retired'; DEPRECATED='deprecated'; PROVISIONAL='provisional'; UNKNOWN='unknown'
class Coding(BaseModel):
    system:str; code:str; display:str|None=None; version:str|None=None; is_primary:bool=False; status:CodingStatus=CodingStatus.UNKNOWN; valid_from:object|None=None; valid_to:object|None=None; display_translations:dict[str,str]=Field(default_factory=dict)
    @staticmethod
    def normalize_system(system):
        return {'ICD-10':'ICD_10','ICD10':'ICD_10','RxNorm':'RXNORM','SNOMED':'SNOMED_CT'}.get(getattr(system,'value',system),getattr(system,'value',system))
@dataclass(frozen=True)
class CodingCrosswalk:
    from_coding:Coding; to_coding:Coding; mapping_source:str; confidence:float

# ICD-10-CN is a national extension of ICD-10 whose codes DO NOT exist in the WHO
# release, so a CN code labelled ICD_10 can never be validated and must not be used
# for billing. The two are told apart by code shape, which the NHSA release
# guarantees: a CN code carries three decimals (A00.000), an `x` placeholder in the
# subdivision (A33.x00) or the clinical-extension suffix (A00.100x001), optionally
# with a dagger/asterisk pair (A01.002+G01*). WHO ICD-10 never exceeds two decimals.
_ICD10_CN_SHAPE = re.compile(r'^[A-Z]\d{2}\.(\d{3}|x\d{2})(x\d{3})?([+*].*)?$')

def is_icd10_cn_code(code:str)->bool:
    """True when ``code`` is an ICD-10-CN national code rather than WHO ICD-10."""
    return bool(_ICD10_CN_SHAPE.match(str(code)))

def resolve_icd_system(system:str, code:str)->str:
    """Attribute an ICD-10-labelled code to ICD_10 or ICD_10_CN by its shape.

    Source files declare plain ``ICD_10`` for both (see the note in
    data/nhsa/nhsa-icd10cn-crosswalk.yaml), so attribution has to be derived. Any
    other system is returned untouched.
    """
    normalized = Coding.normalize_system(system)
    if normalized == 'ICD_10' and is_icd10_cn_code(code):
        return 'ICD_10_CN'
    return normalized

# ATC groups the 2021 WHO restructure replaced. The NHSA catalogue still embeds the
# pre-2021 strings, so a code read out of 医保编码 chars 1:6 can name a group that no
# longer exists — L01X keeps XA/XB/XD/XF/XG/XH/XJ/XK/XL/XM/XU/XX/XY and is missing
# exactly XC and XE. Both moved to their own third-level groups.
RETIRED_ATC_GROUPS={'L01XC':'L01F','L01XE':'L01E'}

# Classes the 医保 catalogue invents that WHO ATC never defined: V02D and V20A have no
# ATC parent at all, and C02CX/H01BX/J07XX/R05XX/S01LX/V04CW are 医保 extensions of a
# real ATC parent. Presenting them as ATC makes 703 codes look validatable when 13 are
# not, so they carry their own system rather than being dropped — the rows hold 573
# Chinese drug names that exist nowhere else.
DRUG_CLASS_CN='DRUG_CLASS_CN'
NHSA_DRUG_CLASSES={'C02CX','H01BX','J07XX','R05XX','S01LX',
                   'V02DC','V02DD','V02DE','V02DX','V04CW','V20AX'}

def resolve_atc_code(code:str)->tuple[str,str]:
    """Map an NHSA-embedded ATC string to the (system, code) that actually defines it.

    Returns ``('ATC', successor)`` for a retired group, ``(DRUG_CLASS_CN, code)`` for a
    class WHO ATC never defined, and ``('ATC', code)`` otherwise.
    """
    value=str(code)
    if value in RETIRED_ATC_GROUPS:
        return 'ATC', RETIRED_ATC_GROUPS[value]
    if value in NHSA_DRUG_CLASSES:
        return DRUG_CLASS_CN, value
    return 'ATC', value

def is_admitted_system(system:str)->bool:
    return Coding.normalize_system(system) in {'ICD_10','ICD_11','RXNORM','SNOMED_CT','LOINC','CPT','ATC','NDC','UCUM','DICOM','MESH','CVX','ICD_9_CM3_CN','ICD_10_CN',DRUG_CLASS_CN}
MEDICAL_CONCEPT_REGISTRY={}

# Cross-service governance records live in unicare_kernel for wire compatibility.
# Re-exporting them here gives terminology clients a domain-facing import without
# creating a second schema or changing serialized field names.
def _kernel_governance():
    from unicare_kernel.medical_contracts import (
        MedicalTerminologyMapping, MedicalTerminologyMappingAudit,
        MedicalTerminologyMappingQuality,
    )
    from unicare_kernel.compliance_contracts import ClinicalTerminologyI18nEntry, ClinicalTermUsage, TranslationSource
    return (MedicalTerminologyMapping, MedicalTerminologyMappingAudit, MedicalTerminologyMappingQuality, ClinicalTerminologyI18nEntry, ClinicalTermUsage, TranslationSource)
