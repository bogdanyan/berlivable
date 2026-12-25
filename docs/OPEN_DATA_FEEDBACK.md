# Rückmeldung zu drei offenen Datensätzen des Landes Berlin

Berlivable ist eine nicht kommerzielle Karte für Hilfe im Alltag. Sie nutzt drei Datensätze aus dem
Berliner Open-Data-Portal. Beim Einlesen sind uns die folgenden Punkte aufgefallen. Wir geben sie
weiter, damit die Daten für alle leichter nutzbar werden.

| Datensatz | WFS-Dienst | Einträge |
|---|---|---|
| [Öffentliche Toiletten](https://daten.berlin.de/datensaetze/offentliche-toiletten-wfs-ad2c0c24) | `toiletten` | 537 |
| [Kühle Räume (Hitzeschutz)](https://daten.berlin.de/datensaetze/kuhle-raume-hitzeschutz-wfs-89e7079b) | `kuehle_raeume` | 140 |
| [Trinkwasserbrunnen](https://daten.berlin.de/datensaetze/trinkwasserbrunnen-wfs-47dba2c3) | `trinkwasserbrunnen` | 242 |

**Stand:** Abruf vom 25.12.2026, verglichen mit einem Abruf vom September 2026. Die Nummern in
diesem Dokument sind `fid` (Toiletten), `id` (Kühle Räume) und `nummer` (Trinkwasserbrunnen).

## Das Wichtigste

1. **Öffnungszeiten einheitlich und maschinenlesbar angeben.** Bei 75 Toiletten und 29 kühlen Räumen
   lässt sich aus dem Text nicht sicher ableiten, wann geöffnet ist.
2. **Bei 14 Toiletten die Uhrzeiten ergänzen.** Dort steht nur noch „April-Oktober“.
3. **Kühlen Räumen dauerhafte Nummern geben.** Fast alle haben zwischen den Abrufen gewechselt.
4. **Änderungen an Feldern und Werten ankündigen** und die Bedeutung der Werte beschreiben.

## Öffentliche Toiletten

### Öffnungszeiten ohne Uhrzeit

Bei diesen 14 Toiletten lautet die Angabe nur „April-Oktober“:
6971, 7026, 7031, 7034, 7035, 7037, 7038, 7041, 7042, 7045, 7049, 7051, 7053, 7054.

Bei 13 davon (alle außer 6971) stand im September noch „24h“. Es bleibt offen, ob sie in der Saison
rund um die Uhr geöffnet sind. Wir zeigen in der Saison deshalb „Öffnungszeiten unbekannt“ an.

**Vorschlag:** Saison und Uhrzeit zusammen angeben, zum Beispiel „April-Oktober, 24h“.

### Öffnungszeiten, die sich nicht auswerten lassen

| Anzahl | Angabe | Nummern |
|---|---|---|
| 32 | Verweis auf andere Öffnungszeiten (Friedhof, Kiosk, Park, Restaurant, Tempelhofer Feld), meist ohne Uhrzeit | 6025, 6033, 6035, 6052–6055, 6057, 6073, 6074, 6078–6081, 6091–6093, 6099–6103, 6120–6125, 6821, 6969, 6972, 6973 |
| 16 | Je nach Jahreszeit verschiedene Zeiten, als Fließtext | 192, 199, 206, 210, 227, 228, 261, 290, 847, 860, 5002, 5029, 6005–6007, 6010 |
| 8 | „Mit Schlüssel während Trauerfeiern“ | 6026–6032, 6034 |
| 7 | Nur bei Veranstaltungen am Olympiastadion oder an der Waldbühne | 171, 200, 203, 274–276, 873 |
| 4 | Tippfehler, siehe unten | 6106, 6112, 6113, 6377 |
| 3 | Zusatz „(Öffnungszeiten des Bürgeramts)“ | 6066, 6071, 6088 |
| 2 | Eigene Zeiten an Feiertagen | 5004, 5008 |
| 2 | „nur während Betriebsablauf“ | 6083, 6085 |
| 1 | Zwei verschiedene Zeiten: „Di-Do: 09:00-15:00“ und „Türen offen Mo-Fr 8:00-15:30“ | 5003 |

Bei weiteren 47 Toiletten fehlt die Angabe ganz. Bei fünf davon (6065, 6070, 6087, 6096, 6097) war
sie im September noch vorhanden.

**Winterschließung:** Die Toiletten 184, 212 und 214 sind mit „24h“ angegeben, schließen aber bei
Frost. Ob sie an einem Wintertag tatsächlich geöffnet sind, geht aus den Daten nicht hervor.

### Tippfehler und Widersprüche

| Nummer | Feld | Angabe | Vermutlich gemeint |
|---|---|---|---|
| 6106 | `oeffnungszeiten` | „Do-Sa: 9-18 Uhe“ | „Uhr“ |
| 6377 | `oeffnungszeiten` | „Sa: 10-14 Uh“ | „Uhr“ |
| 6112, 6113 | `oeffnungszeiten` | „Fr-7-15 Uhr“ | „Fr 7-15 Uhr“ |
| 5029 | `oeffnungszeiten` | „Di-So 12:0-00:00“ | „12:00“ |
| 5002 | `oeffnungszeiten` | April steht in „November-April“ und „April-Mai“, Mai in „April-Mai“ und „Mai-September“ | eindeutige Zeiträume |
| 860 | `standort` | „Görlitzer, Görlitzer hinter Zugang …“ (im September: „Görlitzer Park, Zugang …“) | „Görlitzer Park“ |
| 6377 | `standort` | „Köpenkick“ | „Köpenick“ |

### Geänderte Werte im Feld `symbol`

| September | Dezember |
|---|---|
| `WC` | `Hauptlogo`, `Hauptlogo (nicht UP)` |
| `WC (bei Veranstaltungen)` | `Hauptlogo (nicht UP)`, `Nebenlogo` |
| `Pissoir` | `Pissoir` |

Wir haben keine Beschreibung der neuen Werte gefunden. Am Feld `symbol` ist nicht mehr erkennbar,
welche Toiletten nur bei Veranstaltungen geöffnet sind.

### Zwei Einträge am selben Ort

- **162 und 274** haben denselben Text in `standort` und liegen 4 m auseinander.
- **273 und 276** haben denselben Text in `standort` und liegen 8 m auseinander.

**Vorschlag:** Die Art der Anlage im Standorttext nennen, damit man beide unterscheiden kann.

### Uneinheitliche oder fehlende Angaben

- **`nutzungsentgelt`:** fehlt bei 7 Toiletten (6002, 6016, 6060, 6065, 6070, 6099, 6114).
  Bei drei davon (6002, 6016, 6114) stand im September noch „0“. Es bleibt offen, ob sie weiterhin
  kostenlos sind.
- **`zahlungsart`:**
  - Fehlt bei 18 kostenpflichtigen Toiletten: 6001, 6004, 6012, 6017, 6019–6021, 6023, 6024, 6039,
    6056, 6064, 6075, 6076, 6087, 6097, 6178, 6210.
  - Toilette 230 ist kostenlos, nennt aber „Karte/App“.
  - Barzahlung heißt „Bargeld“, „bar“ oder „Bar“.
- **`barrierefrei`:** fehlt bei 60 Toiletten. Bei zwei (6040, 6041) steht „zum Teil“, ohne Erklärung.
- **`barrierearm`:** Der Unterschied zu `barrierefrei` ist nicht beschrieben. 24 Toiletten sind
  barrierefrei, haben aber keine Angabe in `barrierearm`.
- **`wickeltisch`:** fehlt bei 40 Toiletten.
- **`kategorie`:** „im Straßenland“ und „Im Straßenland“ sind zwei Werte.

## Kühle Räume

### Nummern ohne Bestand

Von 126 Nummern aus dem September bezeichnen 123 im Dezember einen Ort, der mehr als 100 m entfernt
liegt. Beispiel: Nummer 4 war das „Quartiersmanagement Hellersdorfer Promenade“ und ist jetzt „BGS
Gitschiner Str. 38“. Wer Einträge über die Nummer zuordnet, verwechselt die Orte.

**Vorschlag:** Jedem Ort eine dauerhafte Nummer geben und frei gewordene Nummern nicht neu vergeben.
Bei den Toiletten ist das gut gelöst: Alle 509 Toiletten, die in beiden Abrufen vorkommen, haben ihre
Nummer behalten.

### Öffnungszeiten, die sich nicht auswerten lassen

| Anzahl | Angabe | Nummern |
|---|---|---|
| 5 | Abhängig von Veranstaltungen oder Raumbelegung | 48, 77, 130, 134, 136 |
| 4 | Nur oder anders an Hitzetagen | 99, 100, 106, 135 |
| 3 | Wechselnde Öffnungszeiten | 35, 117, 120 |
| 2 | Eigene Zeiten an Feiertagen | 2, 32 |
| 2 | Eigene Zeiten in den Schulferien | 7, 111 |
| 2 | Regel wie „jeden 2. und 4. Di“ oder „jeder erste So im Monat“ | 22, 126 |
| 2 | Offener Zeitraum: „Geschlossen: ab 28.08.2026“, „geöffnet: ab 01.05.“ | 51, 112 |
| 9 | Andere Zusätze, zum Beispiel „nach Vereinbarung“, „bis Sonnenuntergang“, „nur für Frauen“ | 10, 43, 83, 84, 88, 89, 115, 116, 122 |

Bei Nummer 122 steht „Mo Mi,Do 10:00-15:00“. Es fehlt ein Komma oder ein Bindestrich.

Für einen Hitzeschutz-Datensatz ist besonders wichtig, ob ein Ort an Hitzetagen anders geöffnet ist.
Dafür wäre ein eigenes Feld hilfreich.

### Links

Im Feld `link` enden alle 14 Einträge aus Treptow-Köpenick mit einem Leerzeichen und einem
Zeilenumbruch.

## Trinkwasserbrunnen

- **Gleiche Koordinaten:** Die Brunnen 1 („Sangerhauser Weg/ Haselnussweg“, nahe Rosengarten) und 2
  („Britzer Garten“, nahe Tennishalle) haben dieselben Koordinaten, aber verschiedene
  Standortangaben.
- **Störungen ohne Datum:** 8 Brunnen sind als „außer Betrieb“ gemeldet (1, 6, 10, 34, 37, 49, 81,
  131). Bei allen steht im Dezember derselbe Text wie im September. Ohne Datum ist nicht erkennbar,
  ob die Meldung noch gilt.
- **Betriebszeit im Fließtext:** „Betriebszeit: Mai bis Oktober“ steht zusammen mit einem Link im Feld
  `informationen`. Zwei Felder für Beginn und Ende wären eindeutiger.

## Vorschläge für alle drei Datensätze

1. **Öffnungszeiten strukturiert angeben:** in einem festen Format, etwa der Schreibweise von
   OpenStreetMap (`Apr-Oct Mo-Fr 08:00-18:00`), mit einem zweiten Feld für Hinweise.
2. **Saison in eigenen Feldern:** Beginn und Ende getrennt von den Uhrzeiten.
3. **Datum der letzten Änderung** bei jedem Eintrag.
4. **Feste Wertelisten** mit einer kurzen Beschreibung jedes Feldes und jedes Wertes.
5. **Fehlende Angaben kennzeichnen:** „unbekannt“ und „nicht vorhanden“ unterscheiden.
