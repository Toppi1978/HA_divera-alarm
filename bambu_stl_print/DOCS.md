# Bambu STL Druck

Vom iPhone (oder jedem Browser) eine STL-Datei auswählen. Das Add-on slicet sie mit
OrcaSlicer und den originalen Bambu-Lab-Profilen, überträgt sie per LAN auf den Drucker
und startet den Druck über die Bambu-Lab-Integration.

## Voraussetzungen

- Die Bambu-Lab-Integration (HACS, `bambu_lab`) ist eingerichtet und der Drucker ist verbunden.
- Der Drucker ist im gleichen Netz wie Home Assistant.

## Einstellungen

| Option | Bedeutung |
|---|---|
| `printer_ip` | IP-Adresse des Druckers (am Drucker: Einstellungen → WLAN) |
| `access_code` | LAN-Zugangscode (am Drucker: Einstellungen → WLAN / LAN-Only) |
| `printer_profile` | OrcaSlicer-Druckerprofil, z. B. `Bambu Lab A1 0.4 nozzle`, `Bambu Lab P1S 0.4 nozzle` |

## Benutzung am iPhone

1. Home-Assistant-App öffnen → in der Seitenleiste **3D-Druck**.
2. Datei wählen (aus „Dateien“, iCloud, Downloads …).
3. Qualität, Filament, Füllung, Filament-Quelle und Stützen wählen.
4. „Druckbett ist leer und sauber“ abhaken → **Slicen & drucken**.
5. Der Status zeigt Druckzeit, Filamentmenge und ob der Druck gestartet wurde.

Das Modell wird automatisch auf die Platte gelegt und mittig angeordnet (nicht gedreht).
Wer Farben, Modifier oder mehrere Platten braucht, nimmt weiterhin Bambu Studio.
