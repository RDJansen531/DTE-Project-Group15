# Step 4: Machine learning

The ML layer adds three kinds of knowledge to the home model, live during the
replay:

| Knowledge | ML task | Field in `aruba/twin/state` |
| --- | --- | --- |
| What the resident is doing | Classification (activity recognition) | `activity`, `activity_24h` |
| Whether something is unusual | Anomaly detection with learned limits | `alerts`, `alert_limits` |
| Whether the model still fits | Drift monitoring and daily re-learning | `drift`, `alert_limits` |

Everything is fitted on data from before the replayed period.

| Split | Period | Used for |
| --- | --- | --- |
| Train | 4 Nov 2010 to 31 Mar 2011 | Fitting the classifier, learning the first alert limits |
| Validation | April 2011 | Choosing the model, the confidence threshold and the design constants |
| Replay | 1 May to 11 Jun 2011 | Final evaluation only. Scored once, after all choices were fixed. |

## Activity recognition

**Classes.** Six activities, grouped from the annotations:

| Class | Annotated activities | Labelled training readings |
| --- | --- | ---: |
| Sleep | Sleeping | 12,135 |
| Toilet | Bed_to_Toilet | 488 |
| Kitchen | Meal_Preparation, Wash_Dishes | 95,381 |
| Eating | Eating | 5,923 |
| Leisure | Relax | 112,801 |
| Work | Work | 5,308 |

Not predicted: Respirate (6 episodes in the whole recording) and Housekeeping
(33) are too rare to learn or score. Enter_Home and Leave_Home are covered by
the home model's presence logic from Step 3.

**When a prediction is made.** At every motion `ON` reading. The prediction
stands until the next one. While the resident is away there is no activity.
Motion during a sensor fault (Step 3) is not used.

**Features** (90, in `twin/features.py`, identical in training and live). Each
uses only readings at or before the prediction moment.

| Group | Features |
| --- | --- |
| Time of day | Sine and cosine of the hour |
| Recent motion | Count per motion sensor over the last 5 minutes (31), total count, number of rooms with motion |
| Current reading | Which motion sensor just fired (31) |
| Home model state | The resident's room from the Step 3 model (8), time in that room, pause since the previous motion |
| Room history | Time since the last motion in each room (8) |
| Doors | Door readings in the last 5 minutes and open/closed state, per door (6) |

The home model's output is an input to the classifier, so the representation
from Step 3 directly enriches the ML.

**Labels.** A reading is labelled with the annotated activity whose interval
contains it. Readings outside any interval (57% of motion readings) and readings
inside overlapping intervals of different classes are not used for fitting or
scoring. Unlabelled time has no verified ground truth, so no "Other" class is
invented.

**Model comparison** on the validation month (51,975 labelled readings):

| Model | Accuracy | Macro-F1 |
| --- | ---: | ---: |
| Always "Leisure" (majority baseline) | 54.9% | 0.118 |
| Logistic regression | 91.7% | 0.811 |
| Gradient boosting | 92.3% | 0.760 |
| **Random forest** (selected) | 93.4% | **0.886** |

Macro-F1 is the selection criterion because the classes are very unbalanced: it
weighs Toilet (66 validation readings) as much as Leisure (28,554). All models
use class weights. The random forest has 100 trees, depth at most 20.

The most informative features are the time since the last motion in the
en-suite, office, kitchen and dining area, and whether the resident is in the
office.

**Smoothing was tested and rejected.** Blending each prediction with the
previous ones (time constants of 15 to 120 s) lowered validation macro-F1 from
0.886 to 0.82–0.83, because the features already summarise the last five
minutes and smoothing delays real changes. The twin uses each prediction as it is.

**Guesses.** The twin always shows its best guess. A prediction with confidence
below 0.60 is marked `is_guess: true`. The threshold is the lowest one at which
the remaining predictions are at least 95% correct on validation (95.5%).

**24-hour summary.** `twin/daysummary.py` adds up, over the last 24 hours of
dataset time, how long each activity was shown and how long the resident was
away (`activity_24h`).

### Final result on the replay period

653 labelled hours, 66,908 labelled readings, model and settings fixed beforehand.

| | Per reading | Weighted by time |
| --- | ---: | ---: |
| Accuracy | 97.3% | 99.2% |
| Macro-F1 | 0.946 | 0.957 |
| Majority baseline accuracy | 46.5% | |

| Class | Readings | Precision | Recall | F1 | Hours | F1 by time |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Sleep | 2,345 | 0.99 | 0.99 | 0.99 | 297.5 | 1.00 |
| Toilet | 94 | 0.94 | 1.00 | 0.97 | 1.0 | 0.96 |
| Kitchen | 30,210 | 0.97 | 0.98 | 0.98 | 44.1 | 0.97 |
| Eating | 1,302 | 0.80 | 0.85 | 0.82 | 5.9 | 0.85 |
| Leisure | 31,127 | 0.99 | 0.97 | 0.98 | 296.6 | 0.99 |
| Work | 1,830 | 0.89 | 0.99 | 0.94 | 7.9 | 0.97 |

"Weighted by time" counts each prediction for as long as it stood, which is what
a caregiver looking at the dashboard experiences. Predictions shown as certain
(96.8% of readings) are 98.4% correct. Predictions shown as a guess (3.2%) are
62.2% correct, so the guess mark is informative.

Eating is the weakest class. It is confused with Kitchen and Leisure, the two
rooms next to the dining table.

## Alerts

Each alert compares the live state with a limit learned from normal days. No
alert uses activity labels or the classifier. `AlertLearner` in `twin/alerts.py`
learns the limits and `AlertEngine` applies them.

**Behaviour alerts** (for caregivers and care staff)

| Alert | Raised when | Learned limit (from the training months) |
| --- | --- | --- |
| `unusual_inactivity` | At home with no motion for longer than the limit | 1.5 × the longest silence seen for that room and part of day, at least 30 min. Example: living room in the afternoon 3 h 34 min. |
| `away_unusually_long` | Out of the house for longer than the limit | 99th percentile of earlier trips: 7 h 46 min |
| `night_wandering` | More motion outside the bedroom during sleeping hours than the limit | Sleeping hours are the hours with the resident in the bedroom at least 95% of the time. Limit is the 99th percentile over earlier nights, at least 30 movements. |
| `door_open_too_long` | An exit door is open for longer than the limit | 3 × the 99th percentile of that door's open durations, at least 10 min. Front 24 min, back 1 h 38 min, garage 10 min. |
| `room_too_hot`, `room_too_cold` | A room temperature is outside its range | 0.1th and 99.9th percentile, widened by 2 °C. Example: bedroom 14.5 to 29.5 °C. |

**Sensor alerts** (for operators)

| Alert | Raised when | Limit |
| --- | --- | --- |
| `sensor_fault` | 12 or more motion sensors are ON at the same moment (one person never triggers more than 11) | Fixed; cleared 10 min after the burst ends |
| `sensor_invalid_reading` | A sensor sends a value that cannot be read (`ONc`, `28.55c`) | Fixed; shown for 1 h |
| `sensor_stuck_on` | A motion sensor stays ON for longer than the limit | 5 × that sensor's 99.9th percentile ON duration, at least 10 min |
| `sensor_silent` | A sensor sends nothing for longer than the limit | 2 × that sensor's longest silence, at least 24 h |

During a sensor fault the behaviour alerts are paused, because the motion they
would use is not real. The multipliers and percentiles are design choices, set
on the validation month. Each alert is raised once, stays in `alerts` while its
condition holds, and is cleared when it ends. `alert_raised` and `alert_cleared`
are published on `aruba/twin/events`.

There are no labelled emergencies in the data, so the alerts cannot be scored
for precision and recall. They are validated by rate (about one every three
days) and by inspecting each one against the recording.

## Drift

**What can drift.** The resident's routine changes with the seasons, and the
first limits and the classifier were learned in winter. Two examples are visible
in the data: the resident gets up earlier in spring, and uses the back door for
longer.

**Detection.** `twin/drift.py` summarises each dataset day by the classifier's
mean confidence, the share of guesses and the mix of predicted activities. No
labels are needed, so this works in a live deployment. The last seven days are
compared with a baseline measured on the validation month:

- mean confidence more than 2 standard deviations (of the daily means) below the
  baseline of 0.82, or
- an activity mix further from the baseline than 1.5 times the largest
  week-to-week difference inside the validation month.

Either one sets `drift.model_may_be_outdated`. Over the replay period the daily
mean confidence stayed between 0.74 and 0.87, the 7-day mean ended at 0.80, and
the flag was never set. This agrees with the accuracy staying high.

**Handling: alert limits re-learn themselves.** The alert limits need no labels,
so the twin re-learns them at the start of every dataset day from the previous
60 days (`ADAPT_WINDOW_DAYS` in `twin/intelligence.py`). Two kinds of
observation are left out, so that a problem is never learned as normal:

- anything that broke the limits in force at the time (an unusually long
  silence, absence, door opening or wandering night), and
- anything during a sensor fault. Without this rule the 16 November fault had
  inflated the front-door limit to 3 h 04 min; with it the limit is 24 min.

`alert_limits` in the state shows which limits are in force, when they were
learned and how many observations were left out. The dashboard shows this in
the Sensor health card.

**Static vs adaptive, replay period (42 days).** `ml/evaluate.py` runs both:

| Alert | Static (winter limits) | Adaptive (re-learned daily) |
| --- | ---: | ---: |
| `night_wandering` | 5, all 05:10–05:59 | 4, 02:00–05:00 |
| `door_open_too_long` | 7 (3 are the back door at 1 h 38 min) | 4 (the four 7–24 h front-door openings, caught after 10 min) |
| `away_unusually_long` | 0 | 2 (spring trips are shorter) |
| `unusual_inactivity` | 3 | 3 |
| `sensor_fault` | 1 | 1 |
| `sensor_invalid_reading` | 1 | 1 |
| **Total** | **17** | **15** |

Adaptation removes the seasonal false alarms (getting up at 05:00, longer
back-door use in spring) and catches the long front-door openings sooner. The
cost is that it becomes more sensitive to whatever was rare in recent weeks; the
floor of 30 movements stops the night limit from collapsing when unusual nights
are left out.

**The classifier is not re-trained automatically**, because that needs new
activity labels. If `model_may_be_outdated` is set, annotate a sample of recent
days and re-run `python ml/train.py` on a window that includes them.

## Limitations

- **Only labelled time is scored.** The 99.2% applies to moments an annotator
  labelled. During unlabelled time the twin still shows a best guess, with no
  way to check it.
- **The activity display changes often**, about 280 times per day over the
  replay period, because every motion reading gets its own prediction.
- **Six coarse classes.** Cooking and washing dishes are one class. Housekeeping
  and Respirate are not recognised and show as another class.
- **`unusual_inactivity` and sleep.** The limit depends on the part of day in
  which the last motion happened. With the static limits, going to bed before
  22:00 raised two alerts around midnight. Using the predicted activity "Sleep"
  to pick the limit would fix this and is future work.
- **Visitors** change the motion pattern. The classifier was trained on data
  that includes visits, without knowing when they happened.
- **Alert limits are per resident.** They describe this person's routine and
  would have to be re-learned for another home.

## Run it

Train once (about one minute). This writes `models/`:

```sh
pip install -r requirements.txt
python ml/train.py
```

Evaluate without a broker (each takes a few minutes):

```sh
python ml/evaluate.py --split validation
python ml/evaluate.py --split replay        # the final figures above, adaptive and static
python ml/check_fidelity.py                 # state fidelity against the raw file (Step 3)
```

Live, with the four terminals from Step 3. The twin loads the model by itself:

```sh
mosquitto -c mosquitto/mosquitto.conf
python twin/twin.py
python twin/watch.py
python replay/replay.py --start 2011-05-03T02:00:00 --end 2011-05-03T09:00:00 --speed 300
```

This window shows sleep, a toilet visit at 03:31, getting up, breakfast, and
the resident leaving through the garage.

## Files

| File | Content |
| --- | --- |
| `twin/features.py` | Feature extraction and the class mapping |
| `twin/alerts.py` | Learning the limits and raising alerts |
| `twin/drift.py` | Drift baseline and monitor |
| `twin/daysummary.py` | 24-hour activity totals |
| `twin/intelligence.py` | The ML layer the twin calls after every reading and tick; daily re-learning |
| `ml/train.py` | Fits, compares and saves the model, limits and baseline |
| `ml/evaluate.py` | Runs the full twin over a split and scores it, adaptive and static |
| `ml/check_fidelity.py` | Compares the twin's sensor state with the raw CASAS file |
| `models/training_report.json` | Model comparison and choices |
| `models/alert_thresholds.json` | Every limit learned from the training months |
| `models/alert_learner.joblib` | The learner the twin keeps updating during a replay |
| `models/evaluation_replay.json` | Full final results, including every alert and the daily limits |
| `models/fidelity_replay.json` | State fidelity result |
| `models/activity_model.joblib` | The trained model (45 MB, not in Git, recreated by `ml/train.py`) |
