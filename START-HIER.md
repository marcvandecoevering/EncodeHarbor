# EncodeHarbor — eerste versie

De app staat los van Automisbruik. Er zijn geen wijzigingen aan de website gedaan.

## Lokaal bekijken

De ontwikkelcontainer draait op **http://localhost:8080**.

De app opent direct, zonder gebruikersnaam of wachtwoord.

Zet video's in `.runtime/input`. Na de wachttijd verschijnen ze vanzelf in de wachtrij. De gecomprimeerde kopieën komen in `.runtime/output`. Originelen blijven staan tenzij je in Settings de optie Empty input after conversion inschakelt. Als compressie niets bespaart, komt het origineel ongewijzigd in output.

Het dashboard is Engelstalig, zodat de app geschikt is voor een breder publiek. Er zijn aparte pagina's voor overzicht, bestanden en instellingen. De interface past zich aan op mobiel.

## Op Unraid installeren vóór publicatie

1. Kopieer deze bronmap naar een tijdelijke bouwmap op Unraid (zonder `.runtime`).
2. Open een terminal in die map en bouw het image:
   `docker build -t encodeharbor:1.0.0 .`
3. Kopieer `unraid/encodeharbor-local.xml` naar
   `/boot/config/plugins/dockerMan/templates-user/my-encodeharbor.xml`.
4. Kies **Docker → Add Container → EncodeHarbor**.
5. Stel de invoer-, uitvoer-, werk- en configuratiemap in. Controleer vooral het pad van je cachepool. De invoermap staat op **read/write**, zodat optioneel opruimen mogelijk is. Verwijderen staat standaard uit.
6. Kies een vrije hostpoort, standaard **8080**, en start de container.
7. Open de WebUI; je komt direct op het dashboard.
8. Test met een kopie van enkele video's voordat je een grote bestaande map koppelt.

Je hoeft geen FFmpeg op Unraid zelf te installeren. Dat zit in het image.

## Publicatie

De lokale app is gebouwd. De volgende stap is een eigen GitHub-repository en een publiek containerimage. Daarna maken we de definitieve Unraid-template met echte project-, support- en image-URL's en dienen we die in bij Community Applications.

De meegeleverde GitHub Actions-workflows testen het project en kunnen bij een versietag naar GHCR publiceren. Zie `RELEASING.md` voor de volgorde. De publieke installatie gebruikt ghcr.io/marcvandecoevering/encodeharbor:latest. De Unraid-template staat in de repository marcvandecoevering/unraid-templates; de catalogusaanmelding is een aparte stap.

Werktijden stel je in onder **Settings → Working hours**: begin/einde, weekdagen en tijdzone. Een lopend bestand wordt afgemaakt; buiten het tijdvenster starten geen nieuwe taken.
