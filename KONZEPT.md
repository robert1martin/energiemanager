# Energiemanager – Konzept (Stand 23.12.2026, v0.2)

> Hinweis: Im Code heißen die Einheiten seit v0.7 neutral `main` (= Wir) und `secondary` (= Markus);
> die Namen sind konfigurierbar. Dieses Dokument verwendet weiterhin die konkreten Namen.

Custom Integration `custom_components/energiemanager` für Home Assistant.
Ziel: Akku (84 kWh), PV (15 kWp) und Netz finanziell optimal betreiben und die Hauskaskade
korrekt abrechnen und darstellen.

---

## 1. Topologie (Kaskade)

```
            [Markus]            [WP]                [Wir]   [FoxESS AC-PV 10 kWp (Z4)]
               │                  │                   │        │
 Netz ──Z1──●──┴───────Z2──────●──┴───────Z3──────────●────────┴──── 3× MultiPlus-II 48/5000 (AC-in, 3~)
                                                                       ├── MPPT DC-PV 5 kWp
                                                                       └── Batterie 84 kWh
 ◄── Netzseite (Bezugstarif)                       Eigenseite (PV/Akku) ──►
```

### Messstellen und Vorzeichen
**Positiv = Fluss von der Netzseite nach rechts (Bezug).** Z4 und MPPT: positiv = Erzeugung.

| Messstelle | Bezug kWh | Einspeisung kWh | Leistung |
|---|---|---|---|
| Z1 Netz | `sensor.netzzahler_netz_bezug` | `sensor.netzzahler_netz_einspeisung` | `sensor.netzzahler_grid_power` |
| Z2 | `sensor.z2_bezug` | `sensor.z2_einspeisung` | `sensor.z2_power_total` |
| Z3 | `sensor.z3_bezug` | `sensor.z3_einspeisung` | `sensor.z3_power_total` |
| Z4 PV-AC (FoxESS) | `sensor.pv_zahler_pv_suddach_gesamterzeugung` (Erzeugung) | – | `sensor.pv_zahler_pv_suddach_power` |
| MPPT PV-DC | `sensor.victron_solar_charger_gesamterzeugung` (Erzeugung) | – | `sensor.garage_leistung_pv_ertrag` |
| Victron (optional) | SOC, Batterieleistung, AC-in-Leistung | | |

### Abgeleitete Lasten
- Markus: `L_M = P1 − P2`
- WP: `L_W = P2 − P3`
- Wir: `L_Wir = P3 + P_Z4 − P_VE,ACin`, wenn die AC-in-Leistung der Multis bekannt ist.
  Sonst als Näherung `L_Wir = P3 + P_Z4 + P_DC − P_Bat`; darin stecken dann auch die Verluste und der Ruhestrom der Multis.
- Exakte Energiewerte aus Zählerdifferenzen: `E_M = ΔZ1_netto − ΔZ2_netto` und `E_W = ΔZ2_netto − ΔZ3_netto`

### Herkunftszuordnung (je Messintervall)
Eigenstrom kommt nur von rechts, Netzstrom nur von links:
- Markus: `M_eigen = min(L_M, max(−P2, 0))`, `M_netz = L_M − M_eigen`
- WP: `W_netz = min(L_W, max(P2, 0))`, `W_eigen = L_W − W_netz`
- Wir: `Wir_netz = min(L_Wir, max(P3, 0))`. Netzstrom auf der Victron-Seite, der darüber hinausgeht, ist **Netzladung des Akkus** (wichtig für die Arbitrage-Bilanz).

Prüfung am Zielbild: P1 = 1080, P2 = 180, P3 = −842 ergibt L_M = 900 (komplett Netz) und L_W = 1022 (180 Netz + 842 Eigen). ✔

---

## 2. Abrechnungslogik

T(t) = Netzbezugspreis (fix, später ggf. dynamisch je Slot), f = Mieterfaktor 0,75.

### WP-Aufteilung (3 Parameter)
- h = Anteil Warmwasser am WP-Verbrauch
- w_M = Anteil Markus an der Warmwasserverteilung
- a_M = Anteil Markus an der Wohnfläche (Heizen)
- **Markus-Anteil WP: `s = h·w_M + (1−h)·a_M`**, mein Anteil `1 − s`

| Verbraucher | Netzanteil | Eigenanteil |
|---|---|---|
| Markus zahlt | `M_netz · T` | `M_eigen · f · T` |
| WP gesamt | `W_netz · T` | `W_eigen · f · T` |
| davon Markus | `s` · WP gesamt | |
| davon ich | `(1−s)` · WP gesamt | |

### Wert einer lokal genutzten kWh aus meiner Sicht → Konsequenz für die Steuerung
| Senke | Ersparnis gegenüber Netz | bei T = 30 ct, s = 0,35 |
|---|---|---|
| Wir | T | 30,0 ct |
| WP | (1−s)·T + s·f·T | 27,4 ct |
| Markus | f·T | 22,5 ct |
| Einspeisung | p_sell(t) | variabel |

Eine Akku-kWh an Markus bringt nur 22,5 ct. Wird dieselbe kWh später selbst gebraucht, kostet sie 30 ct.
**Ist Akku-Energie knapp, wird Markus deshalb aus dem Netz versorgt.**
Weil das ESS auf Z1 regelt, ergeben sich drei Setpoint-Stufen:

| Stufe | Grid-Setpoint (Z1) | Akku versorgt |
|---|---|---|
| A „Haus komplett“ | 0 W | Markus, WP, Wir |
| B „ohne Markus“ | `L_M` | WP, Wir |
| C „nur eigene Seite“ | `L_M + L_W` (= Z3 auf 0) | Wir |

Der Optimierer wählt die Stufe nach dem Opportunitätswert der gespeicherten kWh (Schattenpreis aus der DP).

---

## 3. Preise

- Spot `p_spot(t)` aus epex_spot/Energyforecast. Das Attribut `data[]` enthält `start_time`, `end_time` und `price_per_kwh`, in 15-min-Auflösung, mit Prognose über den Day-Ahead hinaus.
- Einspeisung (Direktvermarktung Luox): `p_sell = p_spot · (1 − a%) − b`
- Bezug fix: `p_buy = T`; dynamisch (Option): `p_buy = (p_spot + Netzentgelt + Abgaben) · (1 + MwSt)`
- Arbitrage ist erlaubt, das Messkonzept lässt das Rückspeisen von Netzstrom zu. Dafür gibt es einen Schalter, standardmäßig aus, bis der Optimierer verifiziert ist.

## 4. Randbedingungen der Anlage

- **Multis:** 3× MP-II 48/5000 an AC-in. Laden ca. 3 × 3,8 kW, Entladen ca. 3 × 4 kW, beides als Parameter einstellbar.
- **Ruhestrom:** Parameter `P_idle,inverter` (z. B. 3 × 25 W) und `P_idle,charger_only`.
  Der Optimierer rechnet `P_idle · dt · p` je Slot im Modus „An“ als Kosten. Bringt die Entladung in den nächsten Stunden weniger als diese Kosten,
  wechselt er in den Modus **„Nur Ladegerät“**. Das automatisiert die bisherige manuelle Praxis.
- **FoxESS nicht regelbar:** Bei p_sell < 0 muss die AC-PV-Erzeugung von Last und Akku (max. Ladeleistung) aufgenommen werden.
  Was übrig bleibt, wird zu negativem Preis eingespeist und als Kosten im Optimierer bewertet.
  Daraus folgt die **Pflicht-Restkapazität**: Vor Phasen mit negativen Preisen plant die DP freien Platz im Akku ein,
  passend zur prognostizierten AC-PV-Erzeugung minus Last. Die DC-PV regelt der MPPT selbst ab (Max Feed-in = 0).

## 5. Optimierer

- Horizont bis 48 h, 15-min-Slots, Neuplanung alle 15 min und bei neuen Preisen bzw. Prognosen.
- Dynamische Programmierung über SOC-Stufen (z. B. 0,25 kWh), ohne externe Solver.
- Eingaben: p_buy, p_sell, PV-Prognose (open-meteo Solar Forecast, getrennt nach AC- und DC-Feld, falls möglich), Lastprognose je Senke (Markus, WP, Wir) aus der Historie.
- Parameter: η_Laden, η_Entladen, Lade- und Entladeleistung, Netzlimit, Min-SOC-Reserve, Verschleiß €/kWh, Ruhestrom.
- Kosten je Slot: Bezug·p_buy − Einspeisung·p_sell − Erlöse aus Markus/WP-Anteilen + Verschleiß + Ruhestrom, dazu der Restwert des End-SOC.
- Arbitrage-Schwelle: `p_sell(später)·η_L·η_E > p_buy(jetzt) + Verschleiß (+ Ruhestrom-Anteil)`.
- Ausgabe je Slot: Aktion (`NETZLADEN`, `HALTEN`, `AUTO_A/B/C`, `EINSPEISEN`, `NUR_LADEGERÄT`) und Zielleistung.

## 6. Steuerung Victron (ESS Optimized, kein DESS)

- Entitäten im Options-Flow auswählbar: Grid-Setpoint, Max Feed-in, Max Lade- und Entladeleistung, Min-SOC, Multi-Modus (select: An / Nur Ladegerät / Aus).
- Der Setpoint für Stufe B/C wird **laufend nachgeführt**, weil L_M und L_W schwanken. Dabei gelten Hysterese und Ratenbegrenzung.
- Hauptschalter „Automatik“ und Watchdog. Fehlen Daten, geht alles auf Standardwerte zurück (Setpoint 0, Modus An).

## 7. Darstellung

Eigene Lovelace-Karte `energiemanager-flow-card`, die die Integration mitliefert. Die Optik orientiert sich an power-flow-card-plus v0.6.2, von der nur das Bundle vorliegt.
Layout wie im Zielbild, Netzanteil blau, Eigenanteil orange. Die Karte liest die Sensoren der Integration.

## 8. Stufenplan

1. **Datenerfassung** ✔: Gerüst, Config-Flow, Vorzeichen, Lasten, Herkunft, Energiezähler
2. **Abrechnung** ✔: Parameter (number), Kosten je Partei, WP-Split, Grundgebühren, Einspeisegebühren
   - Startwerte: Bezugspreis 0,2566 €/kWh, Grundgebühr 14,02 €/Monat (Mieter 50 %), Mieterfaktor 75 %,
     WW-Anteil 40 %, Mieter WW 1/3, Mieter Fläche 72/209, damit s = 34,0 %
   - Einspeisung: `p_sell = spot − 3 %·|spot|`, fix 8,93 €/Monat + Vermarktung 2–10 €/Monat (Parameter, Start 5 €)
   - Monats- und Jahreswerte über `utility_meter`-Helfer auf den Kostensensoren
3. **Darstellung** ✔: `custom:energiemanager-flow-card` (eigenes JS, wird automatisch geladen)
4. **Preise und Prognosen** ✔ (Grundstand): 15-min-Raster, Horizont 48 h
   - Preise: Spot aus EPEX-Attribut `data`, daraus Bezug (fix oder dynamisch: (Spot + Entgelte) × 1,19) und Einspeisung
   - PV: open-meteo `wh_period_15m` (heute + morgen) je Anlage, Korrekturfaktor aus Ist/Prognose der letzten 14 Tage (0,5–1,5)
   - Last je Verbraucher aus Recorder-Langzeitstatistik (56 Tage, Halbwertszeit 14 Tage), getrennt nach Werktag/Wochenende und Stunde;
     WP zusätzlich: `+ β · max(0, 15 °C − T)`, T aus Wetterprognose (Fallback: WP-Außenfühler)
   - Wir-Last aus Hausverbrauch (Mittelwert) − Markus − WP; unplausible Stunden (Zählerwechsel) werden verworfen
5. **Optimierer** im Simulationsmodus ✔ (v0.8.0)
   - Dynamische Programmierung über den Akku-Energieinhalt (0,5 kWh Raster, Interpolation), 15-min-Slots bis Ende Preishorizont
   - Betriebsarten je Slot: Akku versorgt alles / Haupteinheit+WP / nur Haupteinheit, halten, Nur Ladegerät, Einspeisen, Netzladen
   - Kosten = Bezug·Preis − Einspeisung·Preis − Zahlungen Nebeneinheit + Verschleiß (1,19 ct/kWh Entladung) + Umschalten;
     Ruhestrom 160 W (an, aus Akku) bzw. 80 W (Nur Ladegerät, aus Netz)
   - Endwert des Rest-SOC: Bezugspreis bis zum Bedarf der nächsten 24 h, darüber Verkaufspreis (je ×0,95)
   - Negativpreise: DC-PV wird bei vollem Akku abgeregelt; AC-PV (FoxESS) nicht – Freiraum wird vorher eingeplant
   - Parameter: SOC 0–100 %, Laden 11 kW, Entladen 12 kW (Dauer), η 95 %/95 %
6. **Steuerung** Victron mit Watchdog
   - TODO: bestehenden Victron-Node-RED-Flow abgleichen (Umschalten „Nur Ladegerät“ bei 48 V u. a.),
     damit keine gegenläufigen Befehle entstehen – Zuständigkeiten klar trennen bzw. Node-RED-Logik ablösen
   - TODO: Boost beim Einspeisen – Plan rechnet konservativ mit 12 kW, Ausführung darf bis 15 kW (≈30 min,
     temperaturabhängig) entladen, wenn der Verkaufspreis über der Schwelle liegt (Mehrerlös ohne Planänderung)
   - TODO: Optimiertes Netzladen / Einspeisen – Bewertung prüfen und transparent machen:
     Einspeisen bedeutet, dass das ganze Haus (Markus, WP) im selben Slot auf Netzstrom läuft. Ladeverluste
     und die entgangene Preisreduktion für Markus/WP (75 %) müssen in die Schwelle eingehen.
     Stand v0.9: Die Slot-Bilanz im Optimierer enthält beides bereits (economics(): Zahlungen der Nebeneinheit
     hängen von z1/z2 ab; Wirkungsgrade in dc_in()). Offen: die angezeigte Arbitrage-Schwelle berücksichtigt
     das noch nicht (reine Formel Bezug/η²) → Schwelle je Slot aus dem Plan ableiten (Grenzwert value_per_kwh)
     und als „effektive Schwelle“ anzeigen; Testfälle mit Haus-Last während Einspeisung ergänzen.
   - ✔ v0.10: Ruhestrom der Multis wird aus dem Verlust-Sensor gelernt (IdleEstimator): Entladefenster à 5 min,
     Regression Verluste = Ruhestrom + k·Leistung (Halbwertszeit 7 Tage); „Nur Ladegerät“ aus AC-Aufnahme ohne
     Akku-/DC-PV-Aktivität. Planer nutzt gelernte Werte (Schalter), Begründung erklärt den Ruhestrom-Effekt.
   - Hinweis Arbitrage: realer Wirkungsgrad MP-II (Hin- und Rückweg) ggf. eher 85–88 % statt 90 % → aus Verlust-Sensor kalibrieren
