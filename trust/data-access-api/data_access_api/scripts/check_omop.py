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

"""Say whether this service can read the trust's OMOP, and if not, why (FLIP#2604).

Run inside the service's own container, so with its settings, after a trust whose OMOP is an external
PostgreSQL starts: by ``up-trust`` (``make -C trust check-omop``) and by the chart's ``deploy-release``.
``/health/omop`` asks the same but names no cause, because it is unauthenticated; here the operator sees
the driver's own message, such as a certificate that does not verify or a refused password.

Exits 0 when the OMOP tables are there, 1 otherwise.
"""

import sys
import time

from sqlalchemy.exc import SQLAlchemyError

from data_access_api.db.backend import get_backend
from data_access_api.db.database import get_engine

ATTEMPTS = 6
WAIT_SECONDS = 5


def main() -> int:
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with get_engine().connect() as connection:
                prepared = get_backend().has_omop_tables(connection)
            break
        except SQLAlchemyError as error:
            if attempt == ATTEMPTS:
                print(f"❌ OMOP cannot be reached: {getattr(error, 'orig', None) or error}")
                return 1
            time.sleep(WAIT_SECONDS)
    if not prepared:
        print("❌ The OMOP database answers but holds no OMOP schema. Prepare it first: make prepare-omop.")
        return 1
    print("✅ OMOP answers and holds the OMOP tables")
    return 0


if __name__ == "__main__":
    sys.exit(main())
