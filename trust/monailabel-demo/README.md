# MONAI Label demo video

Records a clinician's path through MONAI Label on a live trust, as an mp4:

1. sign in to the trust's XNAT and open a CT session in the OHIF viewer;
2. switch on MONAI Label (*Options → Preferences → Experimental*, once per browser);
3. segment the spleen from scratch: add a new empty segment named `spleen`, then run `sam_2d`
   (Segment Anything, under *DeepGrow*) on the spleen's largest slice with a positive click and,
   where the mask leaks, negative (Ctrl) clicks;
4. export the mask to XNAT as a DICOM-SEG ROI collection;
5. wait for the `export_mask` Container Service command and show the NIfTI it wrote beside the
   DICOM-SEG.

The clicks are chosen before recording (`choose_clicks.py`), against the same server the viewer
calls: the first is always positive and deepest inside the spleen (located with
`segmentation_spleen`); extra positive and negative clicks are searched, fewest first, until the
slice's Dice against the session's ground-truth label (or `segmentation_spleen` when there is none)
passes `TARGET_DICE` (default 0.95). The captions report that Dice after each click. Orientation
matters to SAM: on the spleen data written upright one positive click already reaches a Dice of
about 0.95; a 180°-rotated copy of the same scan needed two extra negative clicks. `sam_3d` is not
offered: on the spleen data it spread over the body and ignored negative clicks.

The recording fails unless step 5 happens, so a finished video is also an end-to-end check of
MONAI Label, the viewer, the export and the converter on that trust.

## Prerequisites

- A trust up with `MONAI_LABEL=true` (see [`trust/README.md`](../README.md#monai-label-optional))
  and the `export_mask` command registered in XNAT's Container Service.
- That MONAI Label serving `segmentation_spleen` and `sam_2d`: `MONAI_LABEL_MODELS` must include
  `segmentation_spleen`; the SAM models register on their own.
- A spleen CT session with exactly one scan (the spleen tutorial's data): the recorder saves a new
  ROI collection on it. Sessions differ: one may need a single click, another three.
- Run it **on the trust host**. The browser runs in a container on the host network and reaches
  XNAT and MONAI Label the way a browser on that host would; MONAI Label's registered URL must
  resolve from there. Since FLIP#2549 that URL is web-proxy's `https://localhost:8030`, under the
  trust's own CA, which the recorder's browser does not trust yet: recording needs that fixed first.

## Usage

```sh
make -C trust/monailabel-demo demo-video KIT=GSTT XNAT_EXPERIMENT=XNAT_E02855   # KIT is required: no default trust
# On a site's trust host add HUB=prod (or stag), as for every other trust verb, to read its deployed kit.
# -> trust/monailabel-demo/out/monailabel-demo.mp4 (2560x1600; DEMO_VIDEO_SCALE=3 for 4K)
```

It signs in as the kit's `XNAT_ADMIN_USER`. On failure, `out/failure.png` shows what the recorder
was looking at.

Then cut the documentation GIFs (one per chapter: `enable`, `sam-clicks`, `export`, as listed in
`docs/scripts/live-recorded-gifs.txt`) with the docs pipeline's own ffmpeg settings:

```sh
make -C trust/monailabel-demo demo-gifs   # -> out/gifs/monailabel/monailabel-<chapter>.gif
```

### Publishing the GIFs

Every recording carries the full GIF set, so publish these alongside the existing ones:

1. Fetch the other GIFs:

   ```sh
   uv run docs/scripts/fetch_docs_gifs.py
   ```

2. Copy `out/gifs/monailabel/` into `docs/source/assets/generated/gifs/`.
3. Pin each GIF's sha256 in `docs/scripts/live-recorded-gifs.txt`. The publisher refuses a re-cut
   whose pin is stale and prints the line to fix.
4. Publish to the dataset branch of the PR the GIFs belong to (needs a Hugging Face write token):

   ```sh
   uv run docs/scripts/publish_docs_gifs.py --branch pr-<N> --source-commit <sha>
   ```

5. Rebuild that PR's docs preview.

Once the PR merges, CI carries the GIFs into the dataset's `main`. See [`docs/README.md`](../../docs/README.md#documentation-gifs),
"Documentation GIFs".

## How the video is encoded

Frames come from Playwright's screencast and are encoded with ffmpeg (h264 CRF 18) rather than
Playwright's built-in VP8 recorder, which is soft at this resolution.
