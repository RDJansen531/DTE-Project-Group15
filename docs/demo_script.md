# Demo recording script (about 5 minutes)

Two short replay windows show every part of the twin live. The times below were
checked by running the twin over exactly these windows. Change the speed if your
time limit is different.

| Window | Command values | Real time | What it shows |
| --- | --- | --- | --- |
| A: night and morning | 3 May 02:00–09:00 at 300× | 84 s | Sleep, toilet visit, getting up, breakfast, leaving home; the open front door |
| B: sensor fault | 2 May 20:20–20:45 at 30× | 50 s | 30 motion sensors fire at once; the twin does not believe it |

## Before recording

1. Run `docker compose up --build` once and wait until training has finished, so
   the recording starts in seconds. Then `docker compose down` (not `-v`).
2. Save two terminal outputs to show at the end:

   ```sh
   docker compose run --rm setup python ml/evaluate.py --split replay
   docker compose run --rm setup python ml/check_fidelity.py
   ```

3. Browser at 100% zoom, full screen, on http://localhost:8080. Close other tabs.
4. Have the architecture figure from the report ready (Section 8).

## Script

**0:00–0:30 · Why** (show the dashboard before starting, or a title slide)

> "Older adults increasingly live alone for longer. Our digital twin lets a
> family caregiver, a care coordinator and a facility operator see, live,
> whether the resident is safe and keeping a normal routine, without being in
> the house. It is built on seven months of real sensor data from the CASAS
> Aruba home: 39 motion, door and temperature sensors and one older resident."

**0:30–1:00 · How it is built** (architecture figure, then the terminal)

> "Five services start with one command. The replay sends every sensor reading
> on its own MQTT topic with its original timing, the twin keeps a model of the
> home and adds machine learning, and the dashboard only draws what the twin
> publishes. The replay never sees the twin's code, so it could be swapped for
> real sensors."

Run:

```sh
REPLAY_START=2011-05-03T02:00:00 REPLAY_END=2011-05-03T09:00:00 REPLAY_SPEED=300 docker compose up
```

**1:00–2:40 · Window A, live** (switch to the browser as soon as the twin logs "Replay started")

| Dataset time | Real time | Point at | Say |
| --- | --- | --- | --- |
| 02:00 | 0 s | Header, Alerts card | "It is 2 a.m. on 3 May, playing 300 times faster. One alert is already active: the front door has been open since 17:32 yesterday, while the limit the twin learned from the last 60 days is 10 minutes." |
| 02:00–03:00 | 0–12 s | Resident card, 3D figure in the bedroom | "The twin started from the real state at 2 a.m., built from all earlier readings. She is in the bedroom." The activity shows a dash until the first motion at 03:02. |
| 03:02 | 12 s | Activity card | "Sleep, with confidence 1.0." |
| 03:31 | 18 s | En-suite lights up, activity *Toilet* | Press **Pause**. "A toilet visit. The en-suite has no sensor of its own; we inferred it from the data. The panel shows all six probabilities, and predictions below 60% confidence are marked as a guess." Press **Play**. |
| 05:21 | 40 s | Figure moves to the kitchen | "She gets up at 5:20 and makes breakfast: Kitchen, then Eating." |
| 07:56 | 71 s | Garage door swings, figure disappears 5 min of dataset time later | "She leaves through the garage. After five minutes of silence the twin marks her away." |
| 09:00 | 84 s | *Last 24 hours* card | "A care coordinator gets the totals: hours asleep, in the kitchen, away." |

Optional: press **Restart** to show the replay and the twin start over from the
same initial state, then let it run in the background.

**2:40–3:40 · Window B, a real sensor fault** (new terminal)

```sh
docker compose stop replay
docker compose run --rm replay python replay/replay.py --wait-for-twin 60 \
  --start 2011-05-02T20:20:00 --end 2011-05-02T20:45:00 --speed 30
```

| Dataset time | Real time | Point at | Say |
| --- | --- | --- | --- |
| 20:20 | 0 s | Figure in the living room | "Evening of 2 May, half speed so it is easy to follow." |
| 20:28 | 17 s | All motion spheres light up; *Sensor fault* alert; Sensor health card | "Suddenly 30 motion sensors fire together. One person cannot do that. The twin reports a sensor-network fault to the operator, keeps the resident in the living room where she was, and ignores motion until the fault is over." |
| 20:38 | 37 s | Alert clears | "Ten minutes later it clears. The same fault, back in November, had inflated a learned limit from 24 minutes to three hours, so faults are also left out of learning." |

**3:40–4:30 · Does it match reality?** (the two saved terminal outputs)

> "Everything was tuned on April and scored once on May and June, which the
> model never saw. The twin's sensor state matches an independently parsed raw
> file in all 39,000 checks. It places the resident in the right room 97.6% of
> the time and names the activity correctly for 99.2% of labelled time.
> Routines drift with the seasons, so the twin re-learns its alert limits every
> day: getting up at 5 a.m. in spring no longer counts as night wandering,
> spring back-door use no longer raises alarms, and every long front-door
> opening is still caught, sooner than before."

**4:30–5:00 · Limits and close**

> "It assumes one resident, so visitors are flagged but not tracked, and there
> are no labelled emergencies to score alerts against. Next steps are a
> probabilistic room model for visitors and a sequence model for activities.
> Thank you."

## If something goes wrong

| Problem | Fix |
| --- | --- |
| Header says *broker: not connected* | `docker compose ps`: is `mosquitto` running? Reload the page. |
| Nothing moves after "Replay started" | The replay waits for the twin; check `docker compose logs twin`. |
| You missed a moment | Press **Restart** in the dashboard; window A starts again from 02:00. |
| Window B starts while window A is still waiting | Run `docker compose stop replay` first, as above. |
