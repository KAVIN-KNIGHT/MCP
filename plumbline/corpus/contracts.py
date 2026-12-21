"""Pilot inventory contracts. Candidate labels are never training ground truth."""
from typing import Literal
from pydantic import BaseModel, Field


class PilotRecord(BaseModel):
    sample_id: str = Field(min_length=1)
    source_dataset: str = Field(min_length=1)
    source_group: str = Field(min_length=1)
    family_id: str = Field(min_length=1)
    family_status: Literal['inherited_source_group_not_independently_adjudicated'] = 'inherited_source_group_not_independently_adjudicated'
    local_path: str = Field(min_length=1)
    repository_url: str = Field(min_length=1)
    revision: str = Field(pattern=r'^[0-9a-f]{40,64}$')
    revision_basis: Literal['observed_git_head', 'recorded_collection_index_not_git_verified']
    origin_verified: bool
    expected_revision: str | None = None
    revision_matches_inventory: bool | None = None
    content_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    source_file_count: int = Field(gt=0)
    inventory_fingerprint_matches: bool | None = None
    label: Literal['benign_candidate', 'malicious_poc']
    label_review_status: str = Field(min_length=1)
    split: Literal['train', 'calibration', 'validation', 'test']
    attack_family: str | None = None
    license_file: str | None = None
    license_status: Literal['file_present_terms_not_reviewed', 'not_established']
    training_eligible: Literal[False] = False
    expected_outcome: Literal['not_adjudicated'] = 'not_adjudicated'


class PilotManifest(BaseModel):
    schema_version: Literal['1.0'] = '1.0'
    status: Literal['provisional_not_ground_truth'] = 'provisional_not_ground_truth'
    selection_policy: str
    inventory_checksums: dict[str, str]
    records: list[PilotRecord]
