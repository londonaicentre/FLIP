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

from flip.constants import FlipEvents, FlipTasks
from flip.nvflare.controllers.init_job import InitJob


class InitTraining(InitJob):
    """The controller that is executed pre-training and is a part of the FLIP training model.

    The InitTraining workflow sends a request to the Central Hub, stating that training has initiated
    and executes the client cleanup task on every participating client.
    """

    _cleanup_task = FlipTasks.INIT_TRAINING
    _initiated_event = FlipEvents.TRAINING_INITIATED
