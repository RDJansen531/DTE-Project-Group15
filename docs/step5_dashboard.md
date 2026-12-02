# Step 5: Visualisation

A 3D view of the home in the browser, built with three.js. It updates with every
state the twin publishes during the replay.

## Why this form

The three user groups ask questions about a place: where is the resident, which
door is open, which room is too warm. A model of the home on its floor plan
answers those at a glance, and the panels beside it give the exact values.

| User | What they look at |
| --- | --- |
| Family caregivers | The resident figure in the lit-up room, "last movement", the current activity, the alerts |
| Care coordinators and healthcare staff | The activity with its confidence, the 24-hour activity summary, the event list of room changes, night-time and inactivity alerts |
| Facility operators | The doors, room temperatures, silent-sensor and temperature alerts |

## What is shown

| Element | Meaning | Source in `aruba/twin/state` |
| --- | --- | --- |
| Floor with the CASAS floor plan | The home, to scale with the sensor positions | `config/home.json` |
| Room outlines, lit slab | The room the resident is in. Red when an alert concerns the room. | `rooms[].occupied`, `alerts` |
| Room label | Name and temperature | `rooms[].temperature` |
| Grey spheres | The 31 motion sensors. Orange and enlarged while reporting motion, fading over two seconds. Whole-room sensors light a larger disc. | `sensors[].value` |
| Cubes | The 5 temperature sensors, coloured from blue (16 C) to red (32 C) | `sensors[].value` |
| Bars on the outer wall | The 3 exit doors: green closed, orange and swung open, red when open too long | `doors`, `alerts` |
| Teal figure | The resident, at the sensor that last saw movement. Hidden when away. | `resident` |
| Left panels | Resident, activity with class probabilities and a "guess" mark, doors, rooms | `resident`, `activity`, `doors`, `rooms` |
| Right panels | Active alerts, time per activity over the last 24 hours (including time away), latest events | `alerts`, `activity_24h`, `aruba/twin/events` |
| Top bar | Dataset date and time, Pause/Play and Restart buttons, replay state and speed, broker connection | `dataset_time`, `aruba/replay/status`; buttons publish to `aruba/replay/control` |

Hovering a sensor shows its ID, place, last value and time.

The page contains no logic about the home. It subscribes to `aruba/twin/state`,
`aruba/twin/events` and `aruba/replay/status` over MQTT WebSockets (port 9001)
and draws what arrives. The room outlines are rectangles traced approximately
from the floor plan. They are a drawing aid and are not used by the model.

## Run it (macOS)

Once, download the two browser libraries (three.js 0.160.0 and MQTT.js 5.10.1):

```sh
sh dashboard/get_vendor.sh
```

Then five terminals in the repository root (`source .venv/bin/activate` in each
Python one):

```sh
mosquitto -c mosquitto/mosquitto.conf           # 1 broker
python twin/twin.py                             # 2 twin
python -m http.server 8080                      # 3 web server for the dashboard
open http://localhost:8080/dashboard/           # 4 opens the browser
python replay/replay.py --start 2011-05-03T02:00:00 --end 2011-05-03T09:00:00 --speed 120
```

Drag to rotate, scroll to zoom. Pause freezes the replay and the twin's clock;
Play continues; Restart plays the window again from its start (also after it
has finished). The window and speed are chosen when starting `replay.py`. The top right shows "broker: connected" when the
page has reached Mosquitto.

Good windows for a demo:

| Window | Shows |
| --- | --- |
| `--start 2011-05-03T02:00:00 --end 2011-05-03T09:00:00 --speed 120` | Sleep, toilet visit at 03:31, getting up, breakfast, leaving by the garage, front-door alert (3.5 minutes) |
| `--start 2011-05-03T20:00:00 --end 2011-05-03T21:00:00 --speed 20` | A visit: all doors used, motion in every room, the second-person note (3 minutes) |
| `--start 2011-05-01T08:00:00 --end 2011-05-01T12:00:00 --speed 60` | An ordinary morning (4 minutes) |

## Limitations

- The figure stands at a sensor, since the home has no finer position data.
- With visitors the figure follows the latest confirmed motion and can jump.
- The activity can change several times a minute, as described in Step 4.
- The 24-hour summary only covers time the twin has seen. After a replay starts it
  says how much time it covers, until 24 hours have passed.
- Drift is computed by the twin (`drift` in the state) but not shown, to keep the
  view focused on the users. It is reported with `ml/evaluate.py`.
