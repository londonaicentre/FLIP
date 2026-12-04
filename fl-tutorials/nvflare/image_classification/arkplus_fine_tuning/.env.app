JOB_TYPE=standard
SITE1_IMAGES_DIR=../../../data/arkplus/site1/accession-resources
SITE1_DATAFRAME=../../../data/arkplus/site1/sample_get_dataframe_response.csv
SITE2_IMAGES_DIR=../../../data/arkplus/site2/accession-resources
SITE2_DATAFRAME=../../../data/arkplus/site2/sample_get_dataframe_response.csv
RAW_CHECKPOINT=../../../data/weights/Ark6_swinLarge768_ep50-8b06c9c9.pth
FLIP_PROJECT_ID=
FLIP_QUERY=

# Optional local-run knobs (Makefile defaults: NUM_ROUNDS=3, N_CLIENTS=2, MAX_SAMPLES=128; CLI overrides win, e.g. `make run NUM_ROUNDS=10`)
# NUM_ROUNDS=10
# N_CLIENTS=2
# MAX_SAMPLES=0   # simulator only: rows per site, 0 = full dataset
