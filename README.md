# Dreame Home – Home Assistant integratie

Eigen custom integration om een Dreame robotstofzuiger via de **Dreamehome-cloud** te bedienen.
Protocolkennis is afgeleid van [Tasshack/dreame-vacuum](https://github.com/Tasshack/dreame-vacuum),
maar de code is een eigen, compacte async-implementatie zonder extra dependencies.

## Functies

| Entiteit | Wat |
|---|---|
| `vacuum` | start, pauze, stop, terug naar basis, lokaliseren, zuigkracht |
| `sensor` | batterij, toestand, foutcode, schoonmaaktijd, oppervlak, borstels/filter resterend |
| `select` | zuigkracht, waterhoeveelheid, schoonmaakmodus |
| `button` | waarschuwing wissen |
| service `dreame_home.clean_rooms` | specifieke kamers (segment-id's) schoonmaken |

Status komt realtime binnen via MQTT (push); daarnaast wordt elke 15 seconden gepolld als vangnet.

## Installatie

1. Kopieer `custom_components/dreame_home` naar de `config/custom_components/` map van Home Assistant
   (bijv. via de Samba- of File editor-add-on).
2. Herstart Home Assistant.
3. **Instellingen → Apparaten & diensten → Integratie toevoegen → Dreame Home**.
4. Log in met het e-mailadres en wachtwoord van je Dreamehome-app, regio **Europa** (`eu`).

## Verdiepingen

Bij meerdere opgeslagen kaarten (multi-floor in de Dreamehome-app) krijg je:

- **Knop "Schoonmaken: <verdieping>"** per verdieping: wisselt naar die kaart, wacht tot de robot
  de wissel bevestigt (max. 45 s) en start daarna de standaard schoonmaak. Die gebruikt de
  instellingen die je in de app voor die verdieping hebt ingesteld (kamervolgorde, zuigkracht per kamer).
- **Select "Verdieping"**: alleen wisselen, niet starten.
- **Service `dreame_home.clean_floor`** voor automatiseringen:

```yaml
action: dreame_home.clean_floor
target:
  entity_id: vacuum.mijn_dreame
data:
  floor: Boven   # naam of kaart-id
```

De stofzuiger-entiteit toont de huidige verdieping en de kamers (`rooms`, id → naam) als attributen,
handig voor `clean_rooms`.

## Kamer schoonmaken

- **`select.<robot>_kamer`**: kies een kamer van de huidige verdieping (start nog niets).
- **`button.<robot>_kamer_schoonmaken`**: maakt de gekozen kamer schoon met de huidige
  zuigkracht en waterstand. Niet beschikbaar zolang er geen kamer gekozen is.

## Kaarten

- **`image.<robot>_kaart`**: live kaart met robotpositie en afgelegd pad. Updates komen realtime
  binnen via MQTT (de robot pusht kaartwijzigingen tijdens het schoonmaken). Komen er tijdens het
  schoonmaken 90 s geen updates, dan toont hij een lege kaart ("Geen live kaart beschikbaar"),
  nooit oude data. Attributen: `realtime` (MQTT verbonden), `frames` (aantal ontvangen kaartframes), `error`.
- **`image.<robot>_laatste_schoonmaak`**: kaart met het pad van de laatste afgeronde schoonmaak,
  als controle achteraf. Attribuut `rooms_cleaned` toont welke kamers zijn gedaan. Wordt bijgewerkt
  zodra de robot na een beurt een nieuwe kaart uploadt (cloud wordt max. 1×/min gecontroleerd).
- **`image.<robot>_kaart_<verdieping>`**: opgeslagen kaart per verdieping met kamernamen.
- **`binary_sensor.<robot>_live_kaart_actief`**: aan zolang de live kaart actuele data toont. Gebruik
  hem in een conditionele kaart om automatisch te wisselen tussen live kaart en laatste schoonmaak
  (zie `dashboard/verdiepingen.yaml`).
- **`binary_sensor.<robot>_realtime_verbinding`** (diagnostisch): MQTT-verbinding met de Dreame-cloud.

Op de kaarten (kleuren en stijl van de Dreamehome-app; buurkamers krijgen verschillende kleuren, hout en tegels zijn als lijntjes zichtbaar):

| Wat | Weergave |
|---|---|
| Verboden zone | rood, doorzichtig |
| Niet-dweilen-zone | paars, doorzichtig |
| Virtuele muur | rode lijn |
| Tapijt (gedetecteerd) | donkerder raster in de kamerkleur |
| Tapijt (handmatig) | gearceerd vlak |
| Obstakels | bolletje: blauw = vlek/vloeistof, bruin = dier/uitwerpselen, oranje = kabel/stekkerdoos, grijs = overig |

Obstakels staan alleen op de live kaart en de laatste schoonmaak; het attribuut `obstacles`
telt ze per soort (bijv. `{"wire": 2, "sock": 1}`).

Nieuwere modellen versleutelen kaarten met een sleutel per model. Die komt uit de tabel in
`map_keys.json` (overgenomen uit Tasshack/dreame-vacuum, MIT-licentie; opnieuw te genereren met
`tools/extract_map_keys.js`). Het attribuut `error` op de live kaart laat zien als het misgaat.

Lokaal testen: `.venv\Scripts\python tools\dreame_test.py map` schrijft SVG's naar `tools\maps\`.
Realtime testen: `.venv\Scripts\python tools\dreame_test.py mqtt` toont pushberichten en schrijft
de live kaart naar `tools\maps\live.svg` (vereist `pip install paho-mqtt` in de venv; is al gedaan).

## Kamers schoonmaken

```yaml
action: dreame_home.clean_rooms
target:
  entity_id: vacuum.mijn_dreame
data:
  rooms: [1, 3]
  repeats: 1
  suction_level: standard
  water_volume: 2
```

## Debuggen

```yaml
logger:
  logs:
    custom_components.dreame_home: debug
```

## Nog te doen

- Foto's van obstakels (de app toont een foto per obstakel)
