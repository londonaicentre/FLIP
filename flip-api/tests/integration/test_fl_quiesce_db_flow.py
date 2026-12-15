# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The deploy's FL quiesce (FLIP#2209) against Postgres: the commands as the ECS task runs them."""

import json
from uuid import uuid4

import pytest
from sqlmodel import Session

from flip_api.db.models.main_models import FLJob, FLNets, FLScheduler, SiteConfig
from flip_api.domain.interfaces.site import ISiteDetails
from flip_api.domain.schemas.status import JobStatus, ModelStatus, NetStatus
from flip_api.domain.schemas.types import FLBackend
from flip_api.scripts import fl_quiesce
from flip_api.site_services.services.details_service import update_site_details
from flip_api.utils.site_manager import DEPLOYMENT_MODE_HELD_BY_DEPLOY


@pytest.fixture
def run(integration_engine, capsys):
    def run(*argv: str) -> tuple[int, dict]:
        code = fl_quiesce.main(list(argv), session_factory=lambda: Session(integration_engine))
        (line,) = capsys.readouterr().out.splitlines()
        return code, json.loads(line.removeprefix(fl_quiesce.RESULT_PREFIX))

    return run


def flag(session: Session, key: str) -> bool:
    session.expire_all()
    row = session.get(SiteConfig, key)
    return bool(row and row.value)


def test_a_deploy_holds_an_idle_hub_and_releases_it(run, session) -> None:
    assert run("enter", "--wait-seconds", "0") == (
        0,
        {"command": "enter", "deployment_mode": True, "quiesced": True, "busy": []},
    )
    assert flag(session, fl_quiesce.DEPLOYMENT_MODE)
    assert run("leave") == (0, {"command": "leave", "released": True})
    assert not flag(session, fl_quiesce.DEPLOYMENT_MODE)
    assert not flag(session, DEPLOYMENT_MODE_HELD_BY_DEPLOY)


def test_a_busy_net_is_named_and_the_mode_stays_on_until_leave(run, session) -> None:
    net = FLNets(name=f"net-{uuid4()}", endpoint=f"http://fl-api-{uuid4()}:8000", fl_backend=FLBackend.NVFLARE)
    session.add(net)
    session.flush()
    session.add(FLScheduler(net_id=net.id, status=NetStatus.BUSY))
    session.commit()

    code, result = run("enter", "--wait-seconds", "0")
    assert code == 1
    assert result["busy"] == [net.name]
    assert result["quiesced"] is False
    assert flag(session, fl_quiesce.DEPLOYMENT_MODE)

    assert run("leave")[1]["released"] is True
    assert not flag(session, fl_quiesce.DEPLOYMENT_MODE)


def test_a_net_held_for_a_run_that_was_stopped_does_not_hold_up_the_deploy(run, session, model_factory) -> None:
    """Its abort failed, so it may still be going; a deploy ends it, and may be what repairs its FL server (#2553)."""
    model = model_factory.build(project_id=None, status=ModelStatus.STOPPED, deleted=False)
    net = FLNets(name=f"net-{uuid4()}", endpoint=f"http://fl-api-{uuid4()}:8000", fl_backend=FLBackend.NVFLARE)
    session.add_all([model, net])
    session.flush()
    job = FLJob(model_id=model.id, status=JobStatus.DELETED, fl_backend_job_id="run-1")
    session.add(job)
    session.flush()
    session.add(FLScheduler(net_id=net.id, status=NetStatus.BUSY, job_id=job.id))
    session.commit()

    assert run("enter", "--wait-seconds", "0") == (
        0,
        {"command": "enter", "deployment_mode": True, "quiesced": True, "busy": []},
    )


def test_an_operators_maintenance_window_survives_the_deploy(run, session) -> None:
    session.merge(SiteConfig(key=fl_quiesce.DEPLOYMENT_MODE, value=True))
    session.commit()

    assert run("enter", "--wait-seconds", "0")[1]["quiesced"] is True
    assert run("leave") == (0, {"command": "leave", "released": False})
    assert flag(session, fl_quiesce.DEPLOYMENT_MODE)


def test_a_window_opened_after_an_admin_ended_a_dead_deploys_hold_survives(run, integration_engine, session) -> None:
    """A run that died after ``enter``; the admin turns the mode off, then on again for their own maintenance."""
    run("enter", "--wait-seconds", "0")
    with Session(integration_engine) as db:
        update_site_details(ISiteDetails(banner=None, deploymentMode=False), db)
    with Session(integration_engine) as db:
        update_site_details(ISiteDetails(banner=None, deploymentMode=True), db)
    assert not flag(session, DEPLOYMENT_MODE_HELD_BY_DEPLOY)

    run("enter", "--wait-seconds", "0")
    assert run("leave") == (0, {"command": "leave", "released": False})
    assert flag(session, fl_quiesce.DEPLOYMENT_MODE)
