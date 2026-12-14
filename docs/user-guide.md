# User guide

For people who **use** the platform: look at the dashboard, connect a station, or publish a trained model. No
programming needed for the first two. Your administrator gives you the address of the platform (called
`<DOMAIN>` below, for example `203-0-113-5.sslip.io`) and your logins.

## See the measurements (dashboard)

1. Open `https://dashboard.<DOMAIN>` in your browser and log in.
2. Open **Dashboards**, then the folder of your project (for example **aq**), then its dashboard (for example
   **Air quality: stations**).
3. Choose one or more stations in the **Station** list at the top, and the time range at the top right (for
   example *Last 24 hours*).

For the air-quality project:

| Panel | Meaning |
| --- | --- |
| CO2, Temperature, Humidity, VOC | The readings of each station over time |
| Stations: last measurement | When each station last sent data; **stale** means nothing arrived for 30 minutes: check its power and network |

CO2 above about 1000 ppm usually means the room needs fresh air.

## Connect a new station

Ask the administrator to create the station's login. You receive a **user name** (project and station ID, for
example `aq.PGB`) and a **password**. Enter these settings in the station's MQTT configuration:

| Setting | Value |
| --- | --- |
| Server / host | `mqtt.<DOMAIN>` |
| Port | `8883` |
| TLS / SSL | on |
| User name | e.g. `aq.PGB` |
| Password | the password you received |
| Topic | `aq/PGB/measurements` (project, then your station ID) |
| Message (JSON) | `{"ts": "2026-12-08T12:00:00Z", "TEM": 21.4, "HUM": 41.0, "VOC": 102, "CO2": 612}` |

`ts` is the time of the reading in UTC (the `Z` at the end). Within a minute, the station appears in the
dashboard's station list.

## Get forecasts in your own program (API)

1. Ask the administrator for an **API key** for your project. Keep it secret, like a password.
2. Request `https://api.<DOMAIN>/v1/<project>/forecast` with the key in the header `X-API-Key`, for example:

    ```bash
    curl -H "X-API-Key: <your key>" "https://api.<DOMAIN>/v1/aq/forecast?station=UTEC"
    ```

3. The answer lists, per station, the forecast values for the next steps (for aq: CO2 in ppm, every 15
   minutes), when they were made, and which model version made them. All endpoints: `https://api.<DOMAIN>/docs`
   and the [Forecast API](api.md) page.

Too many requests (more than about one per second) are refused for a moment (`429`); wait and try again.

## Publish a trained model (developers)

Models are trained on your own computer, with a local MLflow for the experiments. Only the chosen model goes to
the platform. With aq_forecasting:

1. Ask the administrator for your MLflow login (`scripts/add-mlflow-user.sh <you>`), and put it in
   aq_forecasting's `.env` as `MLFLOW_TRACKING_USERNAME` and `MLFLOW_TRACKING_PASSWORD`.
2. Train and compare locally:

    ```bash
    uv run python main.py --steps prepare optuna train promote --station UTEC
    ```

3. **Publish** the local `challenger` to the platform. This copies one model version (about 1 MB) and gives it
   the alias **challenger** there:

    ```bash
    uv run python main.py --steps publish --station UTEC --publish.target_uri https://mlflow.<DOMAIN>
    ```

4. **Promote**: compare it with the platform's **champion** on held-out data and switch if it is better (it must
   beat the persistence baseline and the champion by at least 2 %):

    ```bash
    uv run python main.py --steps promote --station UTEC \
      --mlflow.tracking_uri https://mlflow.<DOMAIN> --promotion.apply true
    ```

    `promote` evaluates on the station data of the computer that runs it, so run it where that data is current.

The forecaster uses the new **champion** within a minute; no deploy is needed. The dashboard panel **Model in
use** and `GET /v1/<project>/models` show the version, its MAE against persistence, and where it came from.
**Roll back** by pointing **champion** at the previous version (MLflow → **Models** → the model → version →
aliases).

Train against the platform's MLflow directly only when needed: a full training run logs about 26 MB (plots, data
copies), a published model about 1 MB, and every megabyte is kept in the daily backups.

## Something does not work

| Problem | What to do |
| --- | --- |
| The browser warns about the certificate | On a local installation this is expected: accept it, or ask for the `local-ca.crt` file and trust it. On the cloud it should not happen: tell the administrator. |
| A station shows **stale** | Check the station's power, network and MQTT settings (host, port 8883, TLS on, topic with its own ID). |
| The station cannot connect | The password or the user name is wrong, or the topic uses another station's ID (only its own is allowed). |
| The station connects but no data appears | The message is probably rejected: check that `ts` has a time zone (`Z`), values are numbers, and the keys match the project (e.g. `CO2`). The administrator sees the reason in the ingestion log. |
| MLflow says *401 Unauthorized* | Your MLflow user name or password is wrong. |
