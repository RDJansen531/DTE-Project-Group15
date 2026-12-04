# Aruba Digital Twin

A digital twin of a smart home for aging in place, built on the CASAS Aruba dataset. It replays the recorded sensor data over MQTT, keeps a live model of the home and the resident, recognises activities, raises alerts, and shows everything in a 3D dashboard.

## Run

Requires Docker.

1. Download `new_labeled_data.zip` from https://zenodo.org/records/17180309 and put it in `data/`.
2. Run:
   ```sh
   docker compose up --build
   ```
3. Open http://localhost:8080.

The first run prepares the data and trains the model (takes a few minutes). Later runs start in seconds.

To replay a different period (1 May – 11 June 2011) or speed:
```sh
REPLAY_START=2011-05-02T17:30:00 REPLAY_END=2011-05-02T21:00:00 REPLAY_SPEED=60 docker compose up
```

## Structure

| Folder | Contents |
| --- | --- |
| `scripts/` | Data preparation |
| `replay/` | Sensor replay over MQTT |
| `twin/` | Home model, activity recognition, alerts, drift |
| `ml/` | Training and evaluation |
| `dashboard/` | 3D web dashboard |
| `config/` | Rooms and sensor layout |
| `docker/`, `mosquitto/` | Container setup |

## Validation

```sh
docker compose run --rm setup python twin/evaluate.py --split replay      # room and presence
docker compose run --rm setup python ml/evaluate.py --split replay        # activities, alerts, drift
docker compose run --rm setup python ml/check_fidelity.py                 # state vs. raw data
```
