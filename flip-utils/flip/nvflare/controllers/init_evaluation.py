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

import json
import os

from nvflare.apis.fl_context import FLContext

from flip.constants import FlipEvents, FlipTasks
from flip.nvflare.controllers.init_job import InitJob


class InitEvaluation(InitJob):
    """The controller that is executed pre-evaluation and is a part of the FLIP evaluation model.

    The InitEvaluation workflow sends a request to the Central Hub, stating that evaluation has initiated,
    executes the client cleanup task on every participating client, and checks the app's config.json.
    """

    _cleanup_task = FlipTasks.INIT_TASK
    _initiated_event = FlipEvents.TASK_INITIATED

    def _pre_check(self, fl_ctx: FLContext) -> bool:
        """Check that config.json maps each model to its checkpoint and path, or leaves its entry empty.

        A bad config panics the run, which stops it before the evaluation workflow. The END_RUN the engine
        fires once at the end then uploads the results and reports the error to the hub.

        Args:
            fl_ctx (FLContext): The FL context of the run.

        Returns:
            bool: ``False`` once the run has been panicked.
        """
        self.log_info(fl_ctx, "Checking config.json file...")

        # Look for config.json in the custom directory where user files are placed
        app_root = fl_ctx.get_engine().get_workspace().get_app_dir(fl_ctx.get_job_id())
        config_path = os.path.join(app_root, "custom", "config.json")

        if not os.path.isfile(config_path):
            self.system_panic(f"config.json is a mandatory file at: {config_path}. InitEvaluation exiting.", fl_ctx)
            return False
        with open(config_path, "r") as file:
            config = json.load(file)
        if "models" not in config.keys():
            self.system_panic(
                "In the evaluation pipeline, a models key has to be present in config.json, "
                "mapping the models to their checkpoint and path. InitEvaluation exiting.",
                fl_ctx,
            )
            return False
        for key, model_info in config["models"].items():
            # An empty entry names a model whose weights are already at the trusts (FLIP#1945).
            if model_info and ("checkpoint" not in model_info or "path" not in model_info):
                self.system_panic(
                    "Each model in config.json must have 'checkpoint' and 'path' keys, or be empty. "
                    f"Issue found in model: {key}. InitEvaluation exiting.",
                    fl_ctx,
                )
                return False
        return True
