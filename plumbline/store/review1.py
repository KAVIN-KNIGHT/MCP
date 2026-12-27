"""The store methods Review 1 callers use, expressed through versions and decisions."""
from plumbline.common.hashing import text_hash
from plumbline.common.schemas import CapabilityProfile, Launcher, PinRecord, ScanReport, VersionRecord
from plumbline.store.errors import UnknownVersion
from plumbline.store.ledger import WHOLE_SERVER


class Review1Methods:
    """Mixed into every store. A pin is no longer a record of its own: it is an approved version, seen the old way."""

    def save_scan(self, report: ScanReport, profile: CapabilityProfile) -> VersionRecord:
        return self.add_version(report, profile, None)

    def get_profile(self, server_id: str) -> CapabilityProfile | None:
        latest = self.latest_version(server_id)
        return self.profile(server_id, latest.version_id) if latest else None

    def save_pin(self, pin: PinRecord, manifest: list[dict]) -> VersionRecord:
        server_id, source = pin.server_id, pin.source_snapshot
        if pin.version_id is not None:
            named = self.version(server_id, pin.version_id)
            if named is None:
                raise UnknownVersion(f"{server_id} has no version {pin.version_id}")
            source = named.source_hash
        elif source is None:
            latest, profile = self.latest_version(server_id), self.get_profile(server_id)
            source = latest.source_hash if profile and describes(profile, manifest) else unknown_source(pin.manifest_hash)
        version_id = self._put_pin(pin, source, manifest)
        names = dict.fromkeys(tool["name"] for tool in manifest)
        self.add_decisions(server_id, version_id, [*names, WHOLE_SERVER], "approved", reason="Pinned", at=pin.approved_at)
        return self.version(server_id, version_id)

    def get_pin(self, server_id: str) -> tuple[PinRecord, list[dict]] | None:
        ledger = self.ledger(server_id)
        version_id = ledger.newest_approved()
        if version_id is None:
            return None
        stored = self._pin(server_id, version_id)
        if stored:
            pin, manifest = stored
        else:
            version, report = self.version(server_id, version_id), self.report(server_id, version_id)
            decided = [item.decided_at for item in self.decisions(server_id, version_id) if item.decision == "approved"]
            manifest = self.manifest(server_id, version_id) or []
            pin = PinRecord(server_id=server_id, manifest_hash=version.manifest_hash, profile_ref=report.profile_ref if report else "",
                            launcher=Launcher(command=""), approved_at=decided[-1], source_snapshot=version.source_hash, version_id=version_id)
        # A tool that was denied, or never approved, must not look approved to a caller that only knows pins.
        return pin, [tool for tool in manifest if version_id in ledger.approvals(tool["name"])]

    def dashboard_snapshot(self) -> dict:
        servers = self.servers()
        latest = {server_id: self.latest_version(server_id).version_id for server_id in servers}
        found = {
            "reports": [self.report(server_id, version_id) for server_id, version_id in latest.items()],
            "profiles": [self.profile(server_id, version_id) for server_id, version_id in latest.items()],
            "pins": [pin[0] if pin else None for pin in map(self.get_pin, servers)],
        }
        listings = {name: [record.model_dump(mode="json") for record in records if record] for name, records in found.items()}
        return {**listings, "events": self.list_events(), "event_count": self.count_events()}


def unknown_source(manifest_hash: str) -> str:
    """Stands in for the source hash of a pin that never recorded one. It cannot equal the hash of a real source."""
    return f"unknown:{manifest_hash}"


def describes(profile: CapabilityProfile, manifest: list[dict]) -> bool:
    """Was this profile made from these tool definitions?"""
    return {tool.name: tool.declared.description_hash for tool in profile.tools} == {
        str(tool.get("name")): text_hash(str(tool.get("description", ""))) for tool in manifest if isinstance(tool, dict)}
