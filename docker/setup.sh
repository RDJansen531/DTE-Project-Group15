#!/bin/sh
# One-off preparation inside Docker: build the dataset and train the model if they are missing.
set -e
if [ ! -f data/aruba/manifest.json ]; then
  if [ ! -f data/new_labeled_data.zip ]; then
    echo "ERROR: data/new_labeled_data.zip is missing."
    echo "Download it from https://zenodo.org/records/17180309 and put it in the data/ folder."
    exit 1
  fi
  echo "Preparing the Aruba recording (about one minute) ..."
  python scripts/prepare_aruba.py --source data/new_labeled_data.zip --output data/aruba
else
  echo "Prepared data found."
fi
if [ ! -f models/activity_model.joblib ] || [ ! -f models/alert_learner.joblib ]; then
  echo "Training the activity model and learning the alert limits (about two minutes) ..."
  python ml/train.py
else
  echo "Trained model found."
fi
echo "Setup complete."
