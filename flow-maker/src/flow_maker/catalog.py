"""One answer to "what automation is there?": every host's flows and jobs, and Flow Maker's own pipelines.

Each host is asked live, so a flow recorded in Chromers or a job added to Home Runner shows up without
editing anything here. A host that doesn't answer is listed with the reason.
"""

from __future__ import annotations

from .hosts import HostError, client
from .runs import history, open_issues


def catalog(cfg: dict) -> list[dict]:
    out = []
    for name, spec in cfg.get("pipelines", {}).items():
        last = (history(name, 1) or [None])[0]
        out.append({"kind": "pipeline", "name": name, "host": "flow-maker", "title": spec.get("title", name),
                    "delivers": spec.get("delivers"), "uses": [spec["flow"]] if spec.get("flow") else [],
                    "last_run": last and {"id": last["id"], "status": last["status"], "started": last["started"]},
                    "needs_attention": [r["id"] for r in open_issues(name)] or None})
    for hname, host in cfg.get("hosts", {}).items():
        try:
            c = client(hname, host)
            if host["kind"] == "chromers":
                for f in c.flows():
                    out.append({"kind": "flow", "name": f["name"], "host": hname, "title": f.get("description"),
                                "delivers": f.get("delivers"), "choices": f.get("choices"), "error": f.get("error"),
                                "last_run": f.get("lastRun")})
            elif host["kind"] == "home-runner":
                for j in c.jobs():
                    out.append({"kind": "job", "name": j["name"], "host": hname, "title": j.get("title"),
                                "params": j.get("params")})
            elif host["kind"] == "budget":
                out.append({"kind": "service", "name": hname, "host": hname, "title": host.get("title"),
                            "url": host["url"]})
        except HostError as e:
            out.append({"kind": "host", "name": hname, "host": hname, "title": host.get("title"),
                        "error": str(e)})
    return out
