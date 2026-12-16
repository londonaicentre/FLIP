<!--
    Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.
-->

# Hugging Face

Where FLIP's data and models live on the Hugging Face Hub, who can change them, and how people and CI sign in.

## The organisation

Every FLIP repo is in the [`londonaicentre`](https://huggingface.co/londonaicentre) organisation and in its
[FLIP collection](https://huggingface.co/collections/londonaicentre/flip-6b1c399d3ab6ba3f9b08cbce). The
organisation hosts the AI Centre's other products too, one collection each. Its card is the `README.md` of the
Space `londonaicentre/README`.

| Repo | Type | Read by |
|---|---|---|
| `trust-data` | dataset | trust seeding (`trust/seed_trust.sh`, the Helm chart, the Ansible role), pinned by the date tag in `trust/.data_version` |
| `tutorials-xray-classification` | dataset | the `xray_classification` tutorials (`make -C fl-tutorials download-xray-data`), pinned to a commit |
| `tutorials-arkplus-cxr-classification` | dataset | the Ark+ tutorials, pinned to a commit in `download_arkplus_dataset.py` |
| `docs-gifs` | dataset | every docs build (`docs/scripts/fetch_docs_gifs.py`); written by CI, see below |
| `tutorials-evaluation-3d-seg-model` | model | the spleen evaluation tutorials (`model.safetensors`), pinned to a commit in their `.env.app` and `download_spleen_checkpoint.py` |
| `tutorials-arkplus-cxr-finetuned` | model | the Ark+ multimodel evaluation tutorial (`model.safetensors`), pinned to a commit in its `Makefile` |
| `tutorials-xray-diffusion` | model | nothing at run time: the X-ray diffusion tutorial's README links its trained model |
| `tutorials-brain-mri-latent-diffusion` | model | the brain MRI diffusion tutorials, sha256-checked by `fl-tutorials/datasets/weights/fetch_weights.py` |

What a trust downloads, and the model checkpoints the tutorials start from, are pinned by a tag, a commit or a
checksum, so a push to the repo's `main` cannot change what an existing release fetches: publish a new version under
a new tag (or commit) and move the pin in the same pull request.

Publish model weights as `.safetensors`, which loading cannot run code from. The evaluation loaders read either
format (`flip.export.checkpoint.load_checkpoint`, FLIP#2547), and the tutorials read `model.safetensors`. The two
tutorial checkpoint repos keep their `model.pt` for releases up to v0.18, which read it.

`tutorials-xray-classification` was `flip-fl-base-test-data` until December 2026. Its files still sit under a
`flip-fl-base-test-data/` folder, and it keeps a copy of the spleen checkpoint in `checkpoints/`, because releases up to
v0.18 read both from `main` by those paths. Remove the copy once no supported release reads it.

### The `aicentreflip` account

Until December 2026 these repos belonged to `aicentreflip`, a user account, which cannot have members. They moved to
the organisation with the same names, and Hugging Face redirects the old `aicentreflip/<repo>` URLs (the API,
`resolve/` downloads, `huggingface_hub` and git) to the new ones. Released versions of FLIP and the trusts already
running them still download through those redirects.

Keep the account. A redirect lasts only while the name is held: delete the account and the old URLs break, and anyone
could register `aicentreflip` and serve their own files at URLs that older FLIP versions trust. Nobody signs in to it
for day-to-day work.

## Roles

Organisation roles apply to every repo in the organisation, FLIP's and the other products' alike (per-repo access
needs Hugging Face's paid Resource Groups).

| Role | Can | Give it to |
|---|---|---|
| `admin` | manage members and settings | the few people who run the organisation |
| `write` | push to any repo, including the tags trusts pin to | whoever publishes data or model releases; keep the list short |
| `contributor` | open pull requests on the repos | the rest of the team |
| `read` | see private repos | collaborators who only download |

Invite people under *Settings → Members*: **Add new member** takes a Hugging Face username, **Email link** an email
address (they join with the default role, which an admin then changes).

## People: your own account and a fine-grained token

Sign in as yourself, never with a shared login. Create a **fine-grained** token under *Settings → Access Tokens* with
just what you need, typically:

- *Org permissions*, `londonaicentre`: read and write the repos' contents, and read and write collections;
- *User permissions*: read the gated repos you can access.

Then `uvx hf auth login` (answer *no* to adding it as a git credential unless you push over git) and check with
`uvx hf auth whoami`. Use one token per machine, named after it, so one can be revoked without the others.

## CI: trusted publishing, no stored token

CI writes to one repo, `docs-gifs`, and holds no Hugging Face secret to do it. The repo's
[trusted publisher](https://huggingface.co/docs/hub/trusted-publishers) admits one workflow of
`londonaicentre/FLIP`:

| Workflow | Branch | Writes |
|---|---|---|
| `regenerate_docs_gifs.yml` | `develop` | a new recording on `main` of `docs-gifs` |

A release writes nothing to Hugging Face. `make release-prepare` pins the recording the release ships in
`docs/docs-gifs-release.json`, from the public dataset, and the docs build of that release reads the pin. An
exchanged token can push commits but Hugging Face refuses it to create a tag, which is why releases up to v0.19.0
have a `vX.Y.Z` tag on the dataset and later ones a pin in git (FLIP#2629).

The job asks GitHub for its OIDC identity (`permissions: id-token: write`), and the step that writes exchanges it for
a Hugging Face token scoped to that one repo and valid for an hour:

```yaml
env:
  HF_OIDC_RESOURCE: datasets/londonaicentre/docs-gifs
run: |
  HF_TOKEN="$(uvx --exclude-newer "3 days" --from "huggingface_hub>=1.19" hf auth token)"
  echo "::add-mask::$HF_TOKEN"
  export HF_TOKEN
  uv run docs/scripts/publish_docs_gifs.py ...
```

The exchange succeeds only for the repository, branch and workflow file the publisher names, so a fork, another
branch or another workflow gets nothing. The token stays in that step's shell; `docs/tests/` checks it reaches
exactly one step of the workflow, and that `release.yml` asks for none.

To let another workflow write to a Hugging Face repo, add a trusted publisher in that repo's *Settings → Trusted
Publishers* (it takes the `write` role on the repo), pinned to the repository, the branch and the workflow file; then
give the job `id-token: write` and exchange the token the same way. Do not add an `HF_TOKEN` secret. The token
cannot create tags or branches: write with commits.
