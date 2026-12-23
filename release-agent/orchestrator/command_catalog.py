"""One source for CLI registration and workflow command capabilities; imports are lazy."""
from dataclasses import dataclass
from importlib import import_module


@dataclass(frozen=True)
class CommandModule:
    name: str
    approvals: tuple[str, ...] = ()
    auto_writes: tuple[str, ...] = ()
    checked_writes: tuple[str, ...] = ()

    @property
    def external_writes(self) -> tuple[str, ...]:
        return self.auto_writes + self.checked_writes


# Order is the public --help order. Command modules still own argument semantics.
COMMAND_MODULES = (
    CommandModule("release"),
    CommandModule("readiness"),
    CommandModule("pipeline"),
    CommandModule("notify"),
    CommandModule("drain_cmd"),
    CommandModule("diagnose_cmd"),
    CommandModule("delivery_cmd"),
    CommandModule("deliver_cmd"),
    CommandModule("lockdown"),
    CommandModule("step_action"),
    CommandModule("notice"),
    CommandModule("hotfix_cmd", auto_writes=("trigger-auth-rc-build",)),
    CommandModule(
        "sdk_hotfix_cmd",
        auto_writes=("trigger-sdk-hotfix", "create-sdk-hotfix-prs", "update-auth-sdk-versions"),
    ),
    CommandModule("localization", auto_writes=("launch-localization",)),
    CommandModule("rc_report"),
    CommandModule("telemetry_cmd"),
    CommandModule("distribute", checked_writes=("distribute-tests",)),
    CommandModule("broker_plan"),
    CommandModule("bugbash_chat"),
    CommandModule("bugbash_update"),
    CommandModule("gate_approve", approvals=("approve-orchestrator-gate",)),
    CommandModule("integ_prs_cmd", auto_writes=("create-integration-prs",)),
    CommandModule("oneauth_pr_cmd", auto_writes=("create-oneauth-common-pr",)),
    CommandModule("payload_wiki_cmd", auto_writes=("create-payload-wiki",)),
    CommandModule("china_cmd", checked_writes=("send-china-store-email",)),
    CommandModule(
        "signoff_cmd",
        auto_writes=(
            "start-release-signoff", "start-upload-whats-new", "start-upload-alpha",
        ),
        checked_writes=(
            "start-beta-play-store",
            "start-prod-5-play-store", "start-prod-25-play-store",
            "start-prod-50-play-store", "start-prod-100-play-store",
        ),
    ),
    CommandModule("logs"),
    CommandModule("automation"),
    CommandModule("infra_cmd"),
    CommandModule("structured_read_cmd"),
    CommandModule("paths_cmd"),
    CommandModule("preview_cmd"),
    CommandModule("help_cmd"),
    CommandModule("environment_cmd"),
    CommandModule("console_rpc"),
)

APPROVAL_COMMANDS = frozenset(verb for item in COMMAND_MODULES for verb in item.approvals)
AUTO_WRITE_COMMANDS = frozenset(verb for item in COMMAND_MODULES for verb in item.auto_writes)
CHECKED_WRITE_COMMANDS = frozenset(verb for item in COMMAND_MODULES for verb in item.checked_writes)
EXTERNAL_WRITE_COMMANDS = AUTO_WRITE_COMMANDS | CHECKED_WRITE_COMMANDS


def register_commands(subparsers):
    for item in COMMAND_MODULES:
        before = set(subparsers.choices)
        import_module(f"orchestrator.commands.{item.name}").register(subparsers)
        added = set(subparsers.choices) - before
        missing = set(item.approvals + item.external_writes) - added
        if missing:
            raise ValueError(f"Command module {item.name} did not register declared capabilities: {sorted(missing)}")
