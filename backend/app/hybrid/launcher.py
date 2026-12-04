"""Start, inspect and stop local Structura services."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import json
import webbrowser
from uuid import uuid4

from .control_services import prepare_controls
from .deployment import ROOT, launcher_command, prepare, start, stop, probe, stop_candidate


class Launcher:
    def __init__(self, runtime_root=None, base_port=8100, *, parallel_admin_start=False, defer_admin_portal=False):
        self.root = Path(runtime_root or ROOT / ".runtime" / "hybrid-saas").resolve()
        self.configs = prepare(self.root, base_port)
        self.platform = next(config for config in self.configs if config.kind == "platform")
        self.controls = prepare_controls(self.platform)
        self.parallel_admin_start = parallel_admin_start
        self.defer_admin_portal = defer_admin_portal
        self.launcher_id = str(uuid4())
        self.opened = {}
        self.progress = lambda message: None

    def command(self):
        return launcher_command(self.root)

    def launch(self, action="admin", organization=None, open_browser=True):
        if action not in {"all", "admin", "platform", "organization", "simulation"}:
            raise ValueError("Choix de lancement inconnu.")
        admin_action = action in {"admin", "simulation"}
        selected = [self.controls["admin-workbench"]] if admin_action else [self.platform]
        if admin_action and not self.defer_admin_portal:
            selected.append(self.platform)
        if action == "all":
            selected += [c for c in self.configs if c.kind == "organization"]
        elif action == "organization":
            match = next((c for c in self.configs if c.key == organization and c.kind == "organization"), None)
            if not match:
                raise ValueError("Organisation inconnue.")
            selected.append(match)
        started, results, warnings = [], [], []
        parallel = self.parallel_admin_start and admin_action and len(selected) > 1
        with self.command():
            try:
                if parallel:
                    results = self._start_admin_services(selected, started)
                else:
                    for config in selected:
                        self.progress(f"Démarrage : {config.name}…")
                        result = start(config, developer_access=True, launcher_id=self.launcher_id)
                        results.append(result)
                        if result["started"]:
                            started.append(config)
                self.opened.update({config.key: config for config in selected})
            except BaseException as error:
                cleanup_errors = []
                for config in reversed(started):
                    try:
                        stop(config, timeout_seconds=240 if config.service in {"simulation_controller", "admin_workbench"} else 40)
                    except Exception as cleanup_error:
                        if not parallel:
                            raise
                        cleanup_errors.append(f"{config.name} — {cleanup_error}")
                if cleanup_errors:
                    message = "\n".join([str(error), "Vérifiez l’arrêt des services suivants.", *cleanup_errors])
                    raise RuntimeError(message) from error
                raise
        url = self.platform.public_descriptor()["url"] + "/#/login"
        if action == "organization":
            url += "?organization=" + organization
        elif action in {"admin", "simulation"}:
            url = self.controls["admin-workbench"].public_descriptor()["url"] + "/#/login?development_admin=1&next=" + (
                "/agent-workshop" if action == "simulation" else "/")
        elif action == "platform":
            url += "?console=1&next=/platform"
        if open_browser:
            webbrowser.open(url)
        return {"url": url, "services": results, "warnings": warnings}

    def _start_admin_services(self, configs, started):
        pending = []
        error = None
        with ThreadPoolExecutor(max_workers=len(configs)) as pool:
            try:
                for config in configs:
                    self.progress(f"Démarrage : {config.name}…")
                    future = pool.submit(start, config, developer_access=True, launcher_id=self.launcher_id)
                    pending.append((config, future))
            except BaseException as exc:
                error = exc

        # The executor has drained both launches, including a late success
        # after the other service failed. Keep acknowledgements in menu order.
        results = []
        for config, future in pending:
            try:
                result = future.result()
            except BaseException as exc:
                if error is None:
                    error = exc
            else:
                results.append(result)
                if result["started"]:
                    started.append(config)
        if error is not None:
            raise error
        return results

    def status(self):
        rows = []
        configs = [*self.configs, *self.controls.values()]
        with ThreadPoolExecutor(max_workers=len(configs)) as pool:
            healths = list(pool.map(probe, configs))
        for config, health in zip(configs, healths):
            rows.append({"key": config.key, "name": config.name, "port": config.port,
                         "running": health is not None, "pid": health.get("process_id") if health else None})
        return rows

    def stop(self, only=None):
        configs = only if only is not None else [self.controls["simulation"], self.controls["admin-workbench"],
            *(c for c in self.configs if c.kind == "organization"), self.platform]
        results, errors = [], []
        with self.command():
            if only is None:
                configs = [config for config in configs if config.key in self.opened or self.owns(config)]
                if configs:
                    with ThreadPoolExecutor(max_workers=len(configs)) as pool:
                        active = list(pool.map(stop_candidate, configs))
                    configs = [config for config, pending in zip(configs, active) if pending]
            if not configs:
                self.progress("Aucun service ouvert par ce lanceur à arrêter.")
            if configs:
                with ThreadPoolExecutor(max_workers=len(configs)) as pool:
                    pending = {}
                    for config in configs:
                        self.progress(f"Arrêt du service actif : {config.name}…")
                        future = pool.submit(stop, config, timeout_seconds=240 if config.service in {"simulation_controller", "admin_workbench"} else 40)
                        pending[future] = config
                    for future in as_completed(pending):
                        config = pending[future]
                        try:
                            result = future.result()
                            results.append(result)
                            if result.get("stopped"):
                                self.opened.pop(config.key, None)
                            self.progress(f"Arrêt confirmé : {config.name}.")
                        except (RuntimeError, OSError) as exc:
                            errors.append(f"{config.name} : {exc}")
        if errors:
            raise RuntimeError("\n".join(errors))
        return results

    def owns(self, config):
        record = config.data_dir / ".process.json"
        if not record.exists():
            return False
        metadata = json.loads(record.read_text(encoding="utf-8"))
        return metadata.get("launcher_id") == self.launcher_id and metadata.get("installation_id") == str(config.installation_id)
