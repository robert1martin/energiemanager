# Energiemanager (Home Assistant Custom Integration)

Stand v0.3.0: Datenerfassung, Abrechnung und Flow-Karte. Konzept und Stufenplan stehen in `KONZEPT.md`.

## Installation
1. `custom_components/energiemanager` nach `/config/custom_components/` kopieren.
2. Home Assistant neu starten.
3. Unter Einstellungen → Geräte & Dienste → Integration hinzufügen → **Energiemanager** die Messstellen prüfen. Sie sind vorbelegt.
4. Die Parameter (Preise, Anteile) unter dem Gerät „Energiemanager“ → Konfiguration anpassen.

## Einheiten
Die Kaskade kennt zwei Wohneinheiten:
- **Haupteinheit (`main`):** rechts auf der Victron-Seite, ihr gehört die PV/Akku-Anlage
- **Nebeneinheit (`secondary`):** links zwischen Z1 und Z2, bekommt Strom zum Netztarif bzw. Eigenstrom mit Faktor

Die Namen (Standard „Wir“ / „Markus“) werden im Config-Flow vergeben und erscheinen in Entitätsnamen und Karte.
Entity-IDs sind neutral, z. B. `sensor.energiemanager_cost_secondary_total`.

## Flow-Karte
Die Integration lädt die Karte automatisch. Ein Eintrag unter Dashboard-Ressourcen ist nicht nötig, nach einem Update reicht Browser-Neuladen (Strg+F5).

```yaml
type: custom:energiemanager-flow-card
# alles optional:
title: Energiefluss
min_flow: 10          # W, darunter gilt eine Linie als inaktiv
max_flow: 8000        # W, ab hier maximale Animationsgeschwindigkeit
show_price: true
names:               # überschreibt die Namen aus der Integration
  secondary: Markus
  main: Wir
colors:
  grid: "#488fc2"
  own: "#ff9800"
entities:             # einzelne Sensoren überschreiben
  soc: sensor.venus_dc_batterie_ladestand
```

Batterie: Klick auf die obere Hälfte öffnet den SOC, Klick auf die untere Hälfte die Leistung.

Farben: **blau** = Netzstrom, **orange** = Eigenstrom (PV/Akku). An Netz, Z2 und Z3 zeigt die Farbe die Richtung
(blau = Bezug Richtung Haus, orange = Rückfluss Richtung Netz). Leistungen ab 1000 W in kW.
Linien verbinden wie bei power-flow-card-plus immer zwei benachbarte Kreise: zwischen den Zählern (Netz–Z2–Z3)
eine Linie mit Farbe/Richtung aus dem Durchfluss; in jeden Verbraucher je eine Linie von beiden Nachbarn, parallel
mit knappem Abstand. PV DC (MPPT, vor dem Shunt gemessen) mündet von oben in den Akku-Kreis (DC-Bus). Ein Klick auf einen Kreis öffnet die Detailansicht des Sensors.

## Prognosen (Stufe 4)
Sensoren `sensor.energiemanager_fc_*` zeigen den Wert der aktuellen Viertelstunde. Im Attribut `forecast` steht die
Zeitreihe für 48 h als `[{t, v}, ...]`. Diese Attribute speichert der Recorder nicht.

```yaml
type: custom:apexcharts-card
graph_span: 48h
span: { start: minute }
series:
  - entity: sensor.energiemanager_fc_pv_ac
    data_generator: return entity.attributes.forecast.map(p => [new Date(p.t).getTime(), p.v]);
  - entity: sensor.energiemanager_fc_load_total
    data_generator: return entity.attributes.forecast.map(p => [new Date(p.t).getTime(), p.v]);
```

Die Lastmodelle werden beim Start und täglich um 03:07 neu aus der Recorder-Statistik gelernt.

## Optimierer (Stufe 5, nur Simulation)
`sensor.energiemanager_plan_mode` zeigt die geplante Betriebsart der aktuellen Viertelstunde. Der ganze Fahrplan steht im
Attribut `plan` als `[{t, mode, p, soc, grid}]`. Weitere Sensoren: `plan_power`, `plan_soc` (Verlauf im Attribut `forecast`),
`plan_benefit` (Vorteil gegenüber Standard-ESS über den Horizont) und `arbitrage_threshold`. **Es wird noch nichts gesteuert.**

Jeder Wechsel der Betriebsart trägt eine Begründung, z. B. „Netzladen zu 20,0 ct/kWh für Verkauf/Verbrauch ab 18:00“.
Sie steht im Attribut `reason` und im Logbuch bzw. in der Detailansicht unter „Was ist passiert“.

**Ruhestrom der Multis:** wird aus `sensor.energiemanager_power_inverter_losses` gelernt (Entladephasen bzw. „Nur Ladegerät“
ohne Akku-/PV-Aktivität). `sensor.energiemanager_idle_consumption` zeigt den verwendeten Wert, Quelle und Lernstand;
`switch.energiemanager_use_learned_idle` schaltet zwischen gelerntem und eingestelltem Wert um.

## Monats- und Jahreswerte
Auf die Kostensensoren (`sensor.energiemanager_cost_*`) jeweils einen Helfer **Verbrauchszähler** (utility_meter)
mit Zyklus monatlich bzw. jährlich anlegen.

## Entwicklung
- Tests: `.venv_ha/Scripts/python -m pytest` (pytest-homeassistant-custom-component)
- Kartenvorschau ohne HA: `dev/preview.html` im Browser öffnen
