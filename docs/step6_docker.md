# Step 6: Packaging

The whole twin runs with Docker Compose: broker, data preparation and training,
twin, replay and dashboard.

## Run it

1. Install Docker Desktop and start it.
2. Download `new_labeled_data.zip` from <https://zenodo.org/records/17180309>
   and put it in the `data/` folder of this repository.
3. From the repository root:

   ```sh
   docker compose up --build
   ```

4. Open <http://localhost:8080>.

The first run takes a few minutes: it builds the images, prepares the recording
(about one minute) and trains the model (about two minutes). Later runs start in
seconds because the prepared data stays in `data/aruba/` and the model in a
Docker volume.

Stop with Ctrl+C, then `docker compose down`. To retrain from scratch, run
`docker compose down -v`.

## Choose what to replay

The replay window and speed are environment variables. The default is 3 May
2011 from 02:00 to 09:00 at 120x, which takes 3.5 minutes.

```sh
REPLAY_START=2011-05-03T20:00:00 REPLAY_END=2011-05-03T21:00:00 REPLAY_SPEED=20 docker compose up
```

To replay again without restarting everything:

```sh
docker compose run --rm replay python replay/replay.py --wait-for-twin 60 \
  --start 2011-05-01T08:00:00 --end 2011-05-01T12:00:00 --speed 60
```

The window must lie between 2011-05-01 and 2011-06-12.

## Services

| Service | Image | Role | Ports |
| --- | --- | --- | --- |
| `mosquitto` | `eclipse-mosquitto:2` | MQTT broker | 9001 (WebSockets, for the browser); 1883 stays internal |
| `setup` | this repository | Runs `scripts/prepare_aruba.py` and `ml/train.py` if their outputs are missing, then exits | |
| `twin` | this repository | Home model plus ML layer, publishes `aruba/twin/state` | |
| `replay` | this repository | Publishes the recorded readings, then waits for Restart from the dashboard | |
| `dashboard` | `nginx:alpine` | Serves the 3D view | 8080 |

Start order: `setup` must finish before `twin` starts. `replay` waits until the
twin reports ready on `aruba/twin/status`, so the twin misses no reading.

The Python services share one image (`Dockerfile`). The dashboard image
(`dashboard/Dockerfile`) downloads three.js and MQTT.js during the build unless
they are already in `dashboard/vendor/`.

## Useful commands

```sh
docker compose logs -f twin                                    # transitions and alerts as text
docker compose run --rm setup python ml/evaluate.py --split replay     # final figures
docker compose run --rm setup python ml/check_fidelity.py              # state fidelity check
```

`setup` is used for these because it is the service with write access to the model volume.

The tests are not copied into the image. Run them locally with
`python -m unittest discover tests`.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `setup` exits with "new_labeled_data.zip is missing" | Put the archive in `data/` (step 2) |
| "port is already allocated" for 9001 | A local Mosquitto started with `mosquitto/mosquitto.conf` is running. Stop it with Ctrl+C. |
| Dashboard says "broker: not connected" | Wait for the `mosquitto` container, then reload the page |
| Dashboard shows "waiting for data" | The replay has finished or not started. Run the `docker compose run --rm replay ...` command above. |
