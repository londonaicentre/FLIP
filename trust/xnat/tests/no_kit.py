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

"""The kit file the tests' in-place ``make`` calls read: none, as in CI.

``KIT=<CODE>`` alone makes trust/xnat/Makefile read this checkout's gitignored ``trust/.env.<CODE>.<env>``, whose
values (``NIFTI_TO_SEG``, ``MONAI_LABEL``, ...) change the recipe. Pass ``NO_KIT_FILE`` beside every ``KIT=``.
"""

NO_KIT_FILE = "KIT_FILE=/nonexistent/kit-file"
