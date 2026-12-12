-- Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--     http://www.apache.org/licenses/LICENSE-2.0
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.

-- cdm.location.county: upstream insert_location.sql leaves it empty. A city and zip belong to one
-- county in Synthea's demographics, so it is filled from the patients table.
update cdm.location l
set county = n.county
from (select distinct city, zip, county from native.patients) n
where n.city = l.city and n.zip is not distinct from l.zip;
select count(*) as locations, count(nullif(county, '')) as with_county from cdm.location;
