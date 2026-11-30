# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

from datetime import timezone

from apscheduler.schedulers.background import BackgroundScheduler

from flip_api.config import get_settings
from flip_api.file_services.services.malware_scan_service import reconcile_scanning_files_scheduled_task
from flip_api.fl_services.run_jobs import run_jobs_scheduled_task
from flip_api.fl_services.services.fl_service import keep_fl_api_session_alive
from flip_api.fl_services.watch_jobs import watch_fl_jobs_scheduled_task
from flip_api.private_services.stale_task_recovery import recover_stale_tasks_scheduled_task
from flip_api.project_services.reimport_imaging_project_studies import (
    reimport_imaging_project_studies_scheduled_task,
)
from flip_api.trusts_services.expire_staged_trust_keys import expire_staged_trust_keys_scheduled_task
from flip_api.user_services.access_request import send_access_request_summary_scheduled_task

# Periodic functions to run at set intervals
scheduler = BackgroundScheduler()

if get_settings().SCHEDULE_RUN_JOBS_EXECUTION:
    scheduler.add_job(
        run_jobs_scheduled_task,
        "interval",
        minutes=get_settings().SCHEDULER_RUN_JOBS_RATE,
    )
    # A hub that does not run jobs has none to watch.
    scheduler.add_job(
        watch_fl_jobs_scheduled_task,
        "interval",
        minutes=get_settings().SCHEDULER_FL_JOB_WATCHDOG_RATE,
    )

scheduler.add_job(
    keep_fl_api_session_alive,
    "interval",
    minutes=get_settings().SCHEDULER_KEEP_FL_API_SESSION_ALIVE_RATE,
)
scheduler.add_job(
    reimport_imaging_project_studies_scheduled_task,
    "interval",
    minutes=get_settings().SCHEDULER_REIMPORT_IMAGING_PROJECT_STUDIES_RATE,
)
scheduler.add_job(
    recover_stale_tasks_scheduled_task,
    "interval",
    minutes=get_settings().SCHEDULER_STALE_TASK_RECOVERY_RATE,
)
scheduler.add_job(
    reconcile_scanning_files_scheduled_task,
    "interval",
    minutes=get_settings().SCHEDULER_MALWARE_SCAN_RECONCILE_RATE,
)
scheduler.add_job(
    expire_staged_trust_keys_scheduled_task,
    "interval",
    minutes=get_settings().SCHEDULER_TRUST_KEY_EXPIRY_RATE,
)
# One admin email a day about new access requests, none on a day without any (FLIP#2135). UTC, so the
# trigger needs no timezone database in the image: 08:00 in London in winter, 09:00 in summer.
scheduler.add_job(send_access_request_summary_scheduled_task, "cron", hour=8, timezone=timezone.utc)


def start_scheduler() -> None:
    """Start the background scheduler to run periodic tasks."""
    scheduler.start()
