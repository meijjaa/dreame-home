const fs = require('fs');
const states = {sweeping:["Sweeping","Stofzuigen"],idle:["Idle","Inactief"],paused:["Paused","Gepauzeerd"],error:["Error","Fout"],returning:["Returning","Terug naar basis"],charging:["Charging","Opladen"],mopping:["Mopping","Dweilen"],drying:["Drying","Drogen"],washing:["Washing","Mop wassen"],returning_to_wash:["Returning to wash","Terug om te wassen"],building:["Mapping","Kaart maken"],sweeping_and_mopping:["Sweeping and mopping","Zuigen en dweilen"],charging_completed:["Charging completed","Volledig opgeladen"],upgrading:["Upgrading","Bijwerken"],clean_summon:["Clean summon","Oproepen"],station_reset:["Station reset","Station resetten"],returning_install_mop:["Returning to install mop","Terug om mop te plaatsen"],returning_remove_mop:["Returning to remove mop","Terug om mop te verwijderen"],water_check:["Water check","Watercontrole"],clean_add_water:["Adding water","Water bijvullen"],washing_paused:["Washing paused","Wassen gepauzeerd"],auto_emptying:["Auto emptying","Automatisch legen"],remote_control:["Remote control","Afstandsbediening"],smart_charging:["Smart charging","Slim opladen"],second_cleaning:["Second cleaning","Tweede reiniging"],human_following:["Following","Volgen"],spot_cleaning:["Spot cleaning","Plekreiniging"],returning_auto_empty:["Returning to empty","Terug om te legen"],waiting_for_task:["Waiting for task","Wacht op taak"],station_cleaning:["Station cleaning","Station reinigen"],returning_to_drain:["Returning to drain","Terug om af te voeren"],draining:["Draining","Afvoeren"],auto_water_draining:["Auto draining","Automatisch afvoeren"],emptying:["Emptying","Legen"],dust_bag_drying:["Dust bag drying","Stofzak drogen"],dust_bag_drying_paused:["Dust bag drying paused","Stofzak drogen gepauzeerd"],heading_to_extra_cleaning:["Heading to extra cleaning","Op weg naar extra reiniging"],extra_cleaning:["Extra cleaning","Extra reiniging"],shortcut:["Shortcut","Snelkoppeling"],monitoring:["Monitoring","Bewaken"],monitoring_paused:["Monitoring paused","Bewaken gepauzeerd"]};
const suction = {quiet:["Quiet","Stil"],standard:["Standard","Standaard"],strong:["Strong","Sterk"],turbo:["Turbo","Turbo"]};
const water = {low:["Low","Laag"],medium:["Medium","Gemiddeld"],high:["High","Hoog"]};
const mode = {sweeping:["Sweeping","Zuigen"],mopping:["Mopping","Dweilen"],sweeping_and_mopping:["Sweeping and mopping","Zuigen en dweilen"],mopping_after_sweeping:["Mopping after sweeping","Dweilen na zuigen"]};
const regions = {eu:["Europe","Europa"],us:["United States","Verenigde Staten"],cn:["China","China"],sg:["Singapore / Asia","Singapore / Azië"],ru:["Russia","Rusland"],kr:["South Korea","Zuid-Korea"]};
const opt = (o, i) => Object.fromEntries(Object.entries(o).map(([k, v]) => [k, v[i]]));

function build(i) {
  const L = (en, nl) => (i === 0 ? en : nl);
  return {
    config: {
      step: {
        user: {
          title: L("Dreamehome account", "Dreamehome-account"),
          description: L("Log in with the email and password of your Dreamehome app.", "Log in met het e-mailadres en wachtwoord van je Dreamehome-app."),
          data: { username: L("Email", "E-mailadres"), password: L("Password", "Wachtwoord"), region: L("Region", "Regio") },
          data_description: { region: L("The server region chosen in the Dreamehome app (Europe for the Netherlands).", "De serverregio die in de Dreamehome-app is gekozen (Europa voor Nederland).") },
        },
        device: { title: L("Choose device", "Kies apparaat"), data: { did: L("Device", "Apparaat") } },
        reauth_confirm: {
          title: L("Re-authenticate", "Opnieuw inloggen"),
          description: L("Enter the password for {username}.", "Voer het wachtwoord in voor {username}."),
          data: { password: L("Password", "Wachtwoord") },
        },
      },
      error: {
        invalid_auth: L("Invalid email or password.", "Ongeldig e-mailadres of wachtwoord."),
        cannot_connect: L("Could not reach the Dreame cloud.", "Kan de Dreame-cloud niet bereiken."),
      },
      abort: {
        already_configured: L("This device is already configured.", "Dit apparaat is al geconfigureerd."),
        no_devices: L("No robot vacuums found on this account.", "Geen robotstofzuigers gevonden op dit account."),
        reauth_successful: L("Re-authentication successful.", "Opnieuw inloggen gelukt."),
      },
    },
    selector: { region: { options: opt(regions, i) } },
    entity: {
      sensor: {
        state: { name: L("State", "Toestand"), state: opt(states, i) },
        error: { name: L("Error code", "Foutcode") },
        cleaning_time: { name: L("Cleaning time", "Schoonmaaktijd") },
        cleaned_area: { name: L("Cleaned area", "Gereinigd oppervlak") },
        main_brush_left: { name: L("Main brush left", "Hoofdborstel resterend") },
        side_brush_left: { name: L("Side brush left", "Zijborstel resterend") },
        filter_left: { name: L("Filter left", "Filter resterend") },
      },
      select: {
        suction_level: { name: L("Suction level", "Zuigkracht"), state: opt(suction, i) },
        water_volume: { name: L("Water volume", "Waterhoeveelheid"), state: opt(water, i) },
        cleaning_mode: { name: L("Cleaning mode", "Schoonmaakmodus"), state: opt(mode, i) },
        floor: { name: L("Floor", "Verdieping") },
        room: { name: L("Room", "Kamer") },
      },
      button: {
        clear_warning: { name: L("Clear warning", "Waarschuwing wissen") },
        clean_floor: { name: L("Clean {floor}", "Schoonmaken: {floor}") },
        clean_room: { name: L("Clean room", "Kamer schoonmaken") },
      },
      binary_sensor: {
        live_map_active: { name: L("Live map active", "Live kaart actief") },
        realtime: { name: L("Realtime connection", "Realtime verbinding") },
      },
      image: {
        live_map: { name: L("Map", "Kaart") },
        last_cleaning_map: { name: L("Last cleaning", "Laatste schoonmaak") },
        floor_map: { name: L("Map {floor}", "Kaart {floor}") },
      },
      vacuum: { vacuum: { state_attributes: { fan_speed: { state: opt(suction, i) } } } },
    },
    services: {
      clean_floor: {
        name: L("Clean floor", "Verdieping schoonmaken"),
        description: L(
          "Switch to a floor (saved map) and start the default cleaning configured for it in the Dreamehome app.",
          "Wissel naar een verdieping (opgeslagen kaart) en start de standaard schoonmaak die daarvoor in de Dreamehome-app is ingesteld."
        ),
        fields: {
          floor: { name: L("Floor", "Verdieping"), description: L("Floor name or map id.", "Naam van de verdieping of kaart-id.") },
        },
      },
      clean_rooms: {
        name: L("Clean rooms", "Kamers schoonmaken"),
        description: L("Clean one or more rooms by their segment id.", "Maak een of meer kamers schoon op basis van hun segment-id."),
        fields: {
          rooms: { name: L("Rooms", "Kamers"), description: L("List of room (segment) ids, e.g. [1, 3].", "Lijst met kamer-id's (segmenten), bijv. [1, 3].") },
          repeats: { name: L("Repeats", "Herhalingen"), description: L("Number of passes per room.", "Aantal keer per kamer.") },
          suction_level: { name: L("Suction level", "Zuigkracht"), description: L("Suction level for these rooms.", "Zuigkracht voor deze kamers.") },
          water_volume: { name: L("Water volume", "Waterhoeveelheid"), description: L("Water volume (1-3) for these rooms.", "Waterhoeveelheid (1-3) voor deze kamers.") },
        },
      },
    },
  };
}

const dir = process.argv[2] || require('path').join(__dirname, '..', 'custom_components', 'dreame_home');
fs.mkdirSync(dir + '/translations', { recursive: true });
const dump = (o) => JSON.stringify(o, null, 2) + '\n';
fs.writeFileSync(dir + '/strings.json', dump(build(0)));
fs.writeFileSync(dir + '/translations/en.json', dump(build(0)));
fs.writeFileSync(dir + '/translations/nl.json', dump(build(1)));
