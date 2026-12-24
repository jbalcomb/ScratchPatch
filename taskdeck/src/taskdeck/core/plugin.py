"""Job plugin contract, input fields and discovery.

A job plugin is a class deriving from :class:`JobPlugin` that declares metadata,
the input :class:`Field` list the UI renders as a form, and a
:meth:`JobPlugin.build_pipeline` method. Plugins live in sub-packages of
``taskdeck.jobs`` (auto-discovered) or are installed by third-party packages
under the ``taskdeck.jobs`` entry-point group.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, ClassVar, Iterable

from .copying import JobNature
from .pipeline import Context, Pipeline, ProgressFn, Result, RunReport, StepError

log = logging.getLogger(__name__)


class FieldKind(str, Enum):
    TEXT = "text"
    MULTILINE = "multiline"
    NUMBER = "number"
    CHOICE = "choice"
    TOGGLE = "toggle"
    FILE = "file"  # a path on the device, with a Browse button
    FILES = "files"  # several paths, one per line, with an Add button; coerced to a list


def split_groups(text: Any) -> list[list[str]]:
    """A FILES value as groups of paths: one path per line, groups separated by blank lines."""
    groups: list[list[str]] = [[]]
    for line in str(text or "").splitlines():
        if line.strip():
            groups[-1].append(line.strip())
        elif groups[-1]:
            groups.append([])
    return [g for g in groups if g]


def join_groups(groups: list[list[str]]) -> str:
    return "\n\n".join("\n".join(g) for g in groups if g)


@dataclass(frozen=True)
class Field:
    """One input the job asks for. The UI builds its form from these."""

    name: str
    label: str
    kind: FieldKind = FieldKind.TEXT
    required: bool = False
    default: Any = None
    help: str = ""
    choices: tuple[str, ...] = ()
    secret: bool = False  # masked in the UI; for settings such as API keys
    # A secret setting's shared name (core/credentials.py): stored once under it, for every job using it.
    credential: str = ""
    lines: int = 3  # visible lines for MULTILINE fields
    importable: bool = False  # offer "Import file" to fill the value from a file
    private: bool = False  # never kept in run history (e.g. text sent to another device's clipboard)
    extensions: tuple[str, ...] = ()  # FILE(S) fields: the files Browse offers (".exe", ...); empty = any file
    preview: bool = False  # FILE(S) fields: show thumbnails of the chosen image files under the field
    # FILES fields: the files come in groups, one per thing (e.g. "product"), separated by a blank line;
    # the value is then a list of groups (lists of paths), and the photo picker offers "1 product" / "N products".
    grouped: str = ""
    # FILES fields: adds Take photos, TaskDeck's camera. "receipt": with receipt edge guides and the overlap guide;
    # "page": the plain camera (a note's pages, a cork board)
    camera: str = ""
    # Fields next to each other with the same group are shown together in one box headed by it (e.g. "Bank
    # exports": Daily, Bills and Save). A FILES field in the group takes files given to the whole box: on the
    # desktop, files dropped anywhere on it; on the phone, the box's Add files.
    group: str = ""

    @classmethod
    def text(cls, name: str, label: str, **kw: Any) -> "Field":
        return cls(name, label, FieldKind.TEXT, **kw)

    @classmethod
    def multiline(cls, name: str, label: str, **kw: Any) -> "Field":
        return cls(name, label, FieldKind.MULTILINE, **kw)

    @classmethod
    def number(cls, name: str, label: str, **kw: Any) -> "Field":
        return cls(name, label, FieldKind.NUMBER, **kw)

    @classmethod
    def choice(cls, name: str, label: str, choices: Iterable[str], **kw: Any) -> "Field":
        choices = tuple(choices)
        kw.setdefault("default", choices[0] if choices else None)
        return cls(name, label, FieldKind.CHOICE, choices=choices, **kw)

    @classmethod
    def file(cls, name: str, label: str, **kw: Any) -> "Field":
        return cls(name, label, FieldKind.FILE, **kw)

    @classmethod
    def files(cls, name: str, label: str, **kw: Any) -> "Field":
        kw.setdefault("default", "")
        return cls(name, label, FieldKind.FILES, **kw)

    @classmethod
    def toggle(cls, name: str, label: str, **kw: Any) -> "Field":
        kw.setdefault("default", False)
        return cls(name, label, FieldKind.TOGGLE, **kw)

    def coerce(self, raw: Any) -> Any:
        """Convert a raw UI value into the field's Python type."""
        if self.kind == FieldKind.TOGGLE:
            return bool(raw)
        if self.kind == FieldKind.FILES:
            groups = split_groups(raw)
            if self.required and not groups:
                raise StepError(f"{self.label} is required")
            return groups if self.grouped else [p for g in groups for p in g]
        if raw is None or (isinstance(raw, str) and raw.strip() == ""):
            if self.required:
                raise StepError(f"{self.label} is required")
            return self.default
        if self.kind == FieldKind.NUMBER:
            try:
                return float(raw)
            except (TypeError, ValueError):
                raise StepError(f"{self.label} must be a number") from None
        if self.kind == FieldKind.CHOICE and raw not in self.choices:
            raise StepError(f"{self.label} must be one of: {', '.join(self.choices)}")
        return raw


# The Google account (Drive) jobs sign in with: its settings id, for ``JobPlugin.accounts``.
GOOGLE_ACCOUNT = "account:google"

# For jobs that use the internet: add to the job's ``settings``. On mobile data the job's network
# work waits for Wi-Fi (the app's NetworkMonitor enforces it).
WIFI_ONLY = Field.toggle("wifi_only", "Wi-Fi only",
                         help="Only use the internet on Wi-Fi, not mobile data. On mobile data the job waits "
                              "for Wi-Fi and then carries on by itself.")


@dataclass(frozen=True)
class QuickAction:
    """A preset that shows up in the command palette, e.g. "Convert: km → mi".

    Running it opens the job with ``inputs`` pre-filled.
    """

    title: str
    inputs: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Problem:
    """Something that would make the job fail, found before it runs.

    ``blocking`` problems disable the run button. ``fix`` names where to fix it:
    "settings" adds an "Open settings" button, "recheck" only "Check again",
    "unlock" an "Unlock" (fingerprint) button, and "job:<id>" a button that opens
    that job (e.g. a clean-up job).

    ``settings``: when the check found settings that work (a corrected address, say), the
    host saves them into the job's settings; ``message`` then says what was changed.

    ``ok``: not a problem but something checked that works (see :meth:`passed`). Shown by
    the settings screen's test; the job screen leaves them out.
    """

    message: str
    blocking: bool = True
    fix: str = "settings"
    settings: dict[str, Any] | None = None
    ok: bool = False

    @classmethod
    def passed(cls, message: str) -> "Problem":
        """Something checked that works, e.g. "Budget sheet: SnapShot tab, 15 expenses"."""
        return cls(message, blocking=False, fix="", ok=True)


class NeedsConfirmation(StepError):
    """Raised by :meth:`JobPlugin.commit` when it could go ahead, but only with the user's OK
    (e.g. overwrite an existing row). The UI shows ``message`` and a ``confirm_label``
    button that commits again with ``payload``."""

    def __init__(self, message: str, confirm_label: str, payload: Any):
        super().__init__(message)
        self.confirm_label = confirm_label
        self.payload = payload


@dataclass(frozen=True)
class Follow:
    """Work going on elsewhere that the job screen should show live: ``work(task)`` watches it as a background
    task (progress, notification, Cancel) until it ends. Returned by :meth:`JobPlugin.commit` for what it
    just started, and by :meth:`JobPlugin.resume` for what was already going.

    When ``work`` sets ``task.result`` to a :class:`Result`, the screen shows it like a run's own preview when
    the task is done, with the commit button if it has a payload."""

    title: str
    work: Callable[[Any], str]
    message: str = ""  # commit's confirmation


@dataclass(frozen=True)
class CommitOutcome:
    ok: bool
    message: str
    confirm: NeedsConfirmation | None = None
    follow: Follow | None = None


@dataclass(frozen=True)
class SettingsAction:
    """A button on the job's settings screen, e.g. "Test connection".

    ``run`` receives the settings as currently entered (saved or not) and returns
    text to show under the button, or a :class:`SettingsResult` to also fill in fields.
    It runs off the UI thread.
    """

    label: str
    run: Callable[[dict[str, Any]], str]
    icon: str = "PLAY_ARROW"


@dataclass(frozen=True)
class SettingsResult:
    """What a settings action found: ``text`` shown under the button, and field values put into the
    form (the user still taps Save)."""

    text: str
    values: dict[str, Any] = field(default_factory=dict)


class JobPlugin:
    """Base class every job derives from."""

    id: ClassVar[str] = ""
    title: ClassVar[str] = ""
    description: ClassVar[str] = ""
    category: ClassVar[str] = "General"
    icon: ClassVar[str] = "WORK_OUTLINE"  # name in flet.Icons
    tags: ClassVar[tuple[str, ...]] = ()
    fields: ClassVar[tuple[Field, ...]] = ()
    quick_actions: ClassVar[tuple[QuickAction, ...]] = ()
    # Per-job configuration (URLs, IDs, keys). Edited from the job's settings screen,
    # persisted by the host, and handed to steps as ``ctx.settings``.
    settings: ClassVar[tuple[Field, ...]] = ()
    settings_actions: ClassVar[tuple[SettingsAction, ...]] = ()
    # Use another job's stored settings (same fields) instead of keeping a separate copy.
    settings_from: ClassVar[str] = ""
    # Accounts the job signs in with (their settings ids, e.g. GOOGLE_ACCOUNT), each with the toggle field
    # that turns its use on ("" = always). Their credentials are unlocked (fingerprint) before the job runs,
    # like the job's own secret settings are when it opens. See docs/CREDENTIALS.md.
    accounts: ClassVar[tuple[tuple[str, str], ...]] = ()
    # Jobs that copy files somewhere declare which kind of copy they are; it decides what happens to a
    # same-named file already at the destination (see taskdeck.core.copying and docs/JOB_KINDS.md).
    nature: ClassVar[JobNature | None] = None
    run_label: ClassVar[str] = "Run"
    # Two-phase jobs: the pipeline must be side-effect free and produce a preview whose
    # ``Result.payload`` is passed to :meth:`commit` once the user confirms.
    commit_label: ClassVar[str] = ""
    committed_label: ClassVar[str] = "Done"
    # After a successful commit, empty the inputs and the preview, ready for the next entry (e.g. Daily Log).
    clear_after_commit: ClassVar[bool] = False
    # A job offered as a button after a successful commit, which opens it and runs it (e.g. Update budget after
    # Upload bank exports).
    after_commit_job: ClassVar[str] = ""
    # What files dropped on the job do (TaskDeck Desktop; the phone has no drag and drop): "" puts them in the
    # field they're dropped on; "run" also runs the job; "commit" runs it and, when the preview has something
    # to save (a payload), saves it without waiting for the commit button (Upload bank exports).
    on_drop: ClassVar[str] = ""

    def build_pipeline(self) -> Pipeline:
        raise NotImplementedError

    @property
    def has_commit(self) -> bool:
        return bool(self.commit_label)

    def commit(self, payload: Any, settings: dict[str, Any]) -> "str | Follow":
        """Perform the job's side effect. Raise StepError with a user-facing message on failure.

        Returns a short confirmation message, or a :class:`Follow` when it started something that
        carries on elsewhere, which the screen then shows live.
        """
        raise NotImplementedError

    def resume(self, settings: dict[str, Any]) -> "Follow | Result | None":
        """What this job started earlier (e.g. the app was closed meanwhile): a :class:`Follow` to show it live
        again while it is still going, or a :class:`Result` for how it went, with its payload if there is still
        something to commit. Asked in the background when the job opens; may use the network."""
        return None

    def field_notes(self, raw: dict[str, Any], settings: dict[str, Any]) -> dict[str, str]:
        """Text shown under fields that depends on what's entered, e.g. where the output will go.
        Field name -> note; refreshed as the inputs and the job's settings change."""
        return {}

    def check_ready(self, settings: dict[str, Any]) -> list[Problem]:
        """Fast, offline checks run when the job opens. Override and extend ``super()``."""
        return [Problem(f"Set “{f.label}” in this job's settings.")
                for f in self.settings
                if f.required and not str(settings.get(f.name) or "").strip()]

    def check_ready_online(self, settings: dict[str, Any]) -> list[Problem]:
        """Slower checks that may use the network (run in the background when the job opens).
        Only called when :meth:`check_ready` found nothing blocking."""
        return []

    def history_inputs(self, raw: dict[str, Any]) -> dict[str, Any]:
        """The inputs worth keeping in run history: everything except private fields."""
        private = {f.name for f in self.fields if f.private}
        return {k: v for k, v in raw.items() if k not in private}

    def accounts_needed(self, raw: dict[str, Any]) -> list[str]:
        """The accounts a run with these inputs signs in with (see ``accounts``)."""
        return [account for account, toggle in self.accounts if not toggle or bool(raw.get(toggle))]

    def collect_inputs(self, raw: dict[str, Any]) -> dict[str, Any]:
        return {f.name: f.coerce(raw.get(f.name, f.default)) for f in self.fields}

    def clean_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        """Tidy settings as entered, before they are saved (fast, offline): e.g. add a missing https://.
        Override to fix what can be fixed instead of reporting it later."""
        return values

    def resolve_settings(self, stored: dict[str, Any] | None) -> dict[str, Any]:
        """Stored values merged over defaults. Not validated: steps check what they need."""
        stored = stored or {}
        return {f.name: stored.get(f.name, f.default) for f in self.settings}

    def run(self, raw_inputs: dict[str, Any], on_progress: ProgressFn | None = None,
            ctx: Context | None = None, settings: dict[str, Any] | None = None) -> RunReport:
        """Coerce inputs, build the pipeline and run it. Never raises for user errors."""
        try:
            inputs = self.collect_inputs(raw_inputs)
        except StepError as exc:
            return RunReport(False, None, [], str(exc))
        ctx = ctx or Context(inputs)
        ctx.inputs = inputs
        ctx.settings = self.resolve_settings(settings)
        return self.build_pipeline().run(ctx, on_progress)

    @property
    def settings_id(self) -> str:
        """The job id whose stored settings this job uses."""
        return self.settings_from or self.id

    def attempt_commit(self, payload: Any, settings: dict[str, Any] | None = None) -> CommitOutcome:
        """Run :meth:`commit`, turning any failure into an unsuccessful outcome."""
        try:
            done = self.commit(payload, self.resolve_settings(settings))
            if isinstance(done, Follow):
                return CommitOutcome(True, done.message, follow=done)
            return CommitOutcome(True, done)
        except NeedsConfirmation as exc:
            return CommitOutcome(False, str(exc), exc)
        except StepError as exc:
            return CommitOutcome(False, str(exc))
        except Exception as exc:  # bug or unexpected I/O failure in the plugin
            return CommitOutcome(False, f"{type(exc).__name__}: {exc}")

    def try_commit(self, payload: Any, settings: dict[str, Any] | None = None) -> tuple[bool, str]:
        outcome = self.attempt_commit(payload, settings)
        return outcome.ok, outcome.message

    @property
    def search_text(self) -> str:
        return " ".join([self.title, self.category, self.description, *self.tags])


@dataclass
class SettingsCheck:
    """The outcome of testing a job's settings (see :func:`check_settings`)."""

    settings: dict[str, Any]                       # as tested, with the fixes applied
    passed: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    fixes: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not any(p.blocking for p in self.problems)


def check_settings(plugin: "JobPlugin", values: dict[str, Any]) -> SettingsCheck:
    """Test settings as entered: tidy them (clean_settings), run the job's offline checks and, if
    those pass, its online ones. Fixes the checks found are applied to ``settings``. May use the
    network: call it off the UI thread."""
    settings = plugin.resolve_settings(plugin.clean_settings(dict(values)))
    found = list(plugin.check_ready(settings))
    if not any(p.blocking for p in found):
        try:
            found += plugin.check_ready_online(settings)
        except Exception as exc:  # a broken check must not hide the others
            found.append(Problem(f"Couldn't finish checking: {type(exc).__name__}: {exc}", fix="recheck"))
    fixes = {k: v for p in found if p.settings for k, v in p.settings.items()}
    return SettingsCheck({**settings, **fixes}, [p.message for p in found if p.ok],
                         [p for p in found if not p.ok], fixes)


class PluginRegistry:
    """Holds loaded plugins, keyed by id."""

    def __init__(self) -> None:
        self._plugins: dict[str, JobPlugin] = {}
        self.errors: dict[str, str] = {}

    def register(self, plugin: JobPlugin) -> None:
        if not plugin.id:
            raise ValueError(f"{type(plugin).__name__} has no id")
        if plugin.id in self._plugins:
            raise ValueError(f"duplicate plugin id {plugin.id!r}")
        self._plugins[plugin.id] = plugin

    def get(self, plugin_id: str) -> JobPlugin | None:
        return self._plugins.get(plugin_id)

    def __iter__(self):
        return iter(sorted(self._plugins.values(), key=lambda p: (p.category, p.title)))

    def __len__(self) -> int:
        return len(self._plugins)

    def by_category(self) -> dict[str, list[JobPlugin]]:
        out: dict[str, list[JobPlugin]] = {}
        for p in self:
            out.setdefault(p.category, []).append(p)
        return out

    def discover(self, package: str = "taskdeck.jobs", entry_point_group: str = "taskdeck.jobs") -> "PluginRegistry":
        """Load every plugin in ``package`` plus any installed via entry points.

        A broken plugin is recorded in :attr:`errors` and skipped so one bad job
        never takes the whole app down.
        """
        pkg = importlib.import_module(package)
        for info in pkgutil.iter_modules(pkg.__path__, prefix=f"{package}."):
            self._load(info.name, lambda name=info.name: importlib.import_module(name))
        try:
            from importlib.metadata import entry_points

            for ep in entry_points(group=entry_point_group):
                self._load(ep.name, ep.load)
        except Exception as exc:  # metadata may be unavailable on some Android builds
            log.debug("entry point discovery skipped: %s", exc)
        return self

    def _load(self, name: str, loader: Callable[[], Any]) -> None:
        try:
            obj = loader()
            for plugin in _plugins_from(obj):
                self.register(plugin)
        except Exception as exc:
            log.exception("failed to load plugin %s", name)
            self.errors[name] = f"{type(exc).__name__}: {exc}"


def _plugins_from(obj: Any) -> list[JobPlugin]:
    """Accept a module exposing ``PLUGINS``/``PLUGIN``, a plugin class, or an instance."""
    if isinstance(obj, JobPlugin):
        return [obj]
    if isinstance(obj, type) and issubclass(obj, JobPlugin):
        return [obj()]
    plugins = getattr(obj, "PLUGINS", None) or ([obj.PLUGIN] if hasattr(obj, "PLUGIN") else [])
    return [p for item in plugins for p in _plugins_from(item)]
