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
#

import traceback

from nvflare.apis.client import Client
from nvflare.apis.controller_spec import ClientTask, Task
from nvflare.apis.fl_constant import ReturnCode
from nvflare.apis.fl_context import FLContext
from nvflare.apis.impl.controller import Controller
from nvflare.apis.shareable import Shareable
from nvflare.apis.signal import Signal
from nvflare.app_common.app_constant import AppConstants

from flip import FLIP, FLIPBase
from flip.constants import FlipEvents, FlipTasks
from flip.nvflare.runtime import get_flip_model_id


class InitJob(Controller):
    """The controller that runs first in a FLIP job, specialised by InitTraining and InitEvaluation.

    It fires the subclass's ``_initiated_event``, which the server event handler reports to the Central Hub,
    runs the subclass's ``_cleanup_task`` on every participating client, then runs its ``_pre_check``.
    """

    _cleanup_task: FlipTasks
    _initiated_event: str

    def __init__(
        self,
        model_id: str = "",
        flip: FLIPBase = FLIP(),
        cleanup_timeout: int = 600,
    ) -> None:
        """
        Args:
            model_id (str, optional): ID of the model that the job runs under. When omitted the ID is resolved
                lazily from the app's config.json at first use (``get_flip_model_id``).
            flip (FLIPBase, optional): FLIP instance used for status updates and exception reporting (default: FLIP()).
            cleanup_timeout (int, optional): Timeout for image cleanup, defaults to 600 seconds (10 minutes)

        Raises:
           ValueError: when cleanup_timeout is less than 0
        """

        super().__init__()

        if cleanup_timeout < 0:
            raise ValueError("cleanup_timeout must be greater than or equal to 0.")

        self._model_id_fallback = model_id
        self._model_id: str | None = None
        self.flip = flip
        self._cleanup_timeout = cleanup_timeout

    def _resolve_model_id(self, fl_ctx: FLContext) -> str:
        if self._model_id is None:
            self._model_id = get_flip_model_id(fl_ctx, fallback=self._model_id_fallback)
        return self._model_id

    def start_controller(self, fl_ctx: FLContext) -> None:
        self.log_info(fl_ctx, f"Initializing {type(self).__name__} workflow.")
        engine = fl_ctx.get_engine()
        if not engine:
            self.system_panic(f"Engine not found. {type(self).__name__} exiting.", fl_ctx)
            return

    def control_flow(self, abort_signal: Signal, fl_ctx: FLContext) -> None:
        try:
            self.log_info(fl_ctx, f"Beginning {type(self).__name__} control flow phase.")
            self._set_init_status(fl_ctx)

            self.log_info(fl_ctx, "Beginning initial cleanup task...")

            cleanup_task = Task(
                name=self._cleanup_task.value,
                data=Shareable(),
                timeout=self._cleanup_timeout,
                result_received_cb=self._process_cleanup_result,
            )

            # min_responses=0 waits for every client: one that has not fetched the task by the first reply
            # would otherwise never receive it and start the job on the previous job's images.
            self.broadcast_and_wait(
                task=cleanup_task,
                min_responses=0,
                wait_time_after_min_received=0,
                fl_ctx=fl_ctx,
                abort_signal=abort_signal,
            )

            self.log_info(fl_ctx, "Initial cleanup task completed")

            if not self._pre_check(fl_ctx):
                return

            if self._check_abort_signal(fl_ctx, abort_signal):
                return
        except BaseException as e:
            traceback.print_exc()
            error_msg = f"Exception in {type(self).__name__} control_flow: {e}"
            self.log_exception(fl_ctx, error_msg)
            self.system_panic(str(e), fl_ctx)

    def _pre_check(self, fl_ctx: FLContext) -> bool:
        """Check the job before its main workflow starts. Nothing to check unless a subclass overrides it.

        Args:
            fl_ctx (FLContext): The FL context of the run.

        Returns:
            bool: ``False`` once the run has been panicked.
        """
        return True

    def stop_controller(self, fl_ctx: FLContext) -> None:
        self.log_info(fl_ctx, f"Stopping {type(self).__name__} controller")
        self.cancel_all_tasks()

    def process_result_of_unknown_task(
        self, client: Client, task_name: str, client_task_id: str, result: Shareable, fl_ctx: FLContext
    ) -> None:
        self.log_error(fl_ctx, "Ignoring result from unknown task.")

    def _set_init_status(self, fl_ctx: FLContext) -> None:
        try:
            self.log_info(fl_ctx, f"Firing {self._initiated_event} to report the job's start...")
            self.fire_event(self._initiated_event, fl_ctx)
        except Exception as e:
            traceback.print_exc()
            self.log_error(fl_ctx, str(e))
            self.system_panic(str(e), fl_ctx)

    def _check_abort_signal(self, fl_ctx: FLContext, abort_signal: Signal) -> bool:
        if abort_signal.triggered:
            self._phase = AppConstants.PHASE_FINISHED
            self.log_info(fl_ctx, "Abort signal received.")
            self.fire_event(FlipEvents.ABORTED, fl_ctx)
            return True
        return False

    def _process_cleanup_result(self, client_task: ClientTask, fl_ctx: FLContext) -> None:
        result = client_task.result
        client_name = client_task.client.name

        self._accept_cleanup_result(client_name=client_name, result=result, fl_ctx=fl_ctx)

        client_task.result = None

    def _accept_cleanup_result(self, client_name: str, result: Shareable, fl_ctx: FLContext) -> bool | None:
        """Accept one client's cleanup result, panicking the run on an execution failure.

        Args:
            client_name (str): Name of the client that returned the result.
            result (Shareable): The client's cleanup task result.
            fl_ctx (FLContext): The FL context of the run.

        Returns:
            bool | None: ``False`` once the run has been panicked; ``None`` when the result needs
            no action (an OK or unrecognised return code).
        """
        rc = result.get_return_code()

        if rc and rc == ReturnCode.OK:
            return None

        if rc in [ReturnCode.EXECUTION_EXCEPTION, ReturnCode.TASK_UNKNOWN]:
            formatted_exception = result.get_header("exception")

            if formatted_exception is not None:
                self.log_error(fl_ctx, formatted_exception)
                self.flip.send_handled_exception(
                    formatted_exception=formatted_exception,
                    client_name=client_name,
                    model_id=self._resolve_model_id(fl_ctx),
                )

            self.system_panic(
                f"Execution Exception in a client's initial cleanup. {type(self).__name__} exiting.", fl_ctx=fl_ctx
            )
            return False

        return None
