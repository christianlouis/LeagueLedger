# Wallet-Pässe (Apple Wallet / Google Wallet)

Spielerinnen, Spieler und Teams können sich einen Pass in Apple Wallet oder
Google Wallet legen (Issue #180). Der Pass zeigt Liga, Team, die aktuellen
Ligapunkte und den Platz und hat einen QR-Code, der auf eine öffentliche Seite
führt. Die Punkte aktualisieren sich nach jedem veröffentlichten Quizabend.

**Solange keine Zugangsdaten hinterlegt sind, ist alles aus:** keine Buttons im
Profil oder auf der Teamseite, alle Wallet-Adressen (`/wallet`, `/w/...`,
`/wallet/apple/...`) antworten mit 404. Apple und Google sind unabhängig
voneinander: Wer nur Google einrichtet, bekommt nur den Google-Button.

## So sieht es für die Nutzer aus

* Im Profil (Abschnitt "Wallet-Pass") und auf der eigenen Teamseite gibt es den
  Button **"Zur Wallet hinzufügen"**. Er führt auf `/wallet`.
* Auf `/wallet` steht, was der Pass zeigt. Pro Team kann man einen
  **Spielerpass** und einen **Teampass** erstellen, jeweils erst nach einem
  Häkchen ("Ich möchte einen Spielerpass. Wer den QR-Code scannt, sieht ...").
  Ohne Häkchen wird nichts angelegt.
* Danach: "Zu Apple Wallet hinzufügen" (lädt eine `.pkpass`-Datei) bzw. "In
  Google Wallet speichern" (Weiterleitung zu Google). Daneben eine Vorschau mit
  genau den Feldern, die auf dem Pass stehen, und **"Pass widerrufen"**.

## Datenschutz

* Der QR-Code enthält nur `https://app.leagueledger.net/w/<serial>`. Die
  Seriennummer ist zufällig (32 Hex-Zeichen), nicht aus Nutzer-ID, Name oder
  E-Mail abgeleitet. Auf dem Pass stehen **nie** E-Mail, Benutzername, echter
  Name oder Nutzer-ID, nur der öffentliche Anzeigename, Team, Liga und Punkte.
* Spielerpass: eigene Punkte und Platz nur, wenn man in der Spielertabelle
  sichtbar ist (Profil-Einstellung "Spielertabelle", #215). Wer ausgeblendet
  ist, bekommt die Punkte des Teams; der QR-Code führt dann zur Teamseite statt
  zur Spielerkarte.
* Widerrufen macht die Seriennummer ungültig: `/w/<serial>` antwortet 404, die
  Wallet bekommt beim nächsten Update einen als ungültig markierten Pass ohne
  QR-Code (Google: Status `INACTIVE`). Dasselbe passiert, wenn man das Team
  verlässt oder das Konto löscht.
* Der Datenexport im Profil listet die Pässe (Art, Team, Datum), ohne
  Seriennummer und ohne Token.
* `/w/<serial>` sendet `Referrer-Policy: no-referrer` und `X-Robots-Tag: noindex`.

## Was Christian anlegen muss

### Apple Wallet

Voraussetzung: Apple Developer Program (das Konto, mit dem auch "Mit Apple
anmelden" läuft).

1. **Pass Type ID anlegen**: <https://developer.apple.com/account/resources/identifiers/list/passTypeId>
   → "+" → *Pass Type IDs* → Beschreibung "LeagueLedger", Identifier z. B.
   `pass.net.leagueledger.wallet`. Dieser Identifier ist `APPLE_PASS_TYPE_ID`.
2. **Team ID** ablesen: <https://developer.apple.com/account> → *Membership
   details* → *Team ID* (10 Zeichen). Das ist `APPLE_TEAM_ID`.
3. **Schlüssel und Zertifikatsanfrage (CSR)** lokal erzeugen:

   ```bash
   openssl req -new -newkey rsa:2048 -nodes \
     -keyout pass.key -out pass.csr -subj "/CN=LeagueLedger Wallet"
   ```

4. **Pass-Type-ID-Zertifikat**: In der Pass Type ID → *Create Certificate* →
   `pass.csr` hochladen → `pass.cer` herunterladen und in PEM umwandeln:

   ```bash
   openssl x509 -inform der -in pass.cer -out pass.pem
   ```

   (Alternativ über den Schlüsselbund als `.p12` exportiert:
   `openssl pkcs12 -legacy -in pass.p12 -clcerts -nokeys -out pass.pem` und
   `openssl pkcs12 -legacy -in pass.p12 -nocerts -nodes -out pass.key`.)
5. **Apple WWDR G4** (Zwischenzertifikat) holen und umwandeln:

   ```bash
   curl -O https://www.apple.com/certificateauthority/AppleWWDRCAG4.cer
   openssl x509 -inform der -in AppleWWDRCAG4.cer -out wwdr.pem
   ```

6. Prüfen, dass Schlüssel und Zertifikat zusammenpassen (beide Zeilen gleich):

   ```bash
   openssl x509 -noout -modulus -in pass.pem | openssl md5
   openssl rsa  -noout -modulus -in pass.key | openssl md5
   ```

Das Zertifikat läuft nach etwa einem Jahr ab. Dann Schritt 3 bis 4 wiederholen
und die Werte in 1Password ersetzen; bestehende Pässe bleiben gültig.

Updates per Push: Wenn sich Punkte ändern, schickt LeagueLedger über APNs einen
leeren Push an jedes Gerät, das den Pass hat (mit demselben
Pass-Type-ID-Zertifikat, kein extra Schlüssel nötig). Das Gerät holt sich dann
den neuen Pass über `https://app.leagueledger.net/wallet/apple/v1/...`. Dafür
braucht es nichts weiter; ohne Push sieht man neue Punkte beim manuellen
Aktualisieren des Passes (Pass umdrehen, nach unten ziehen).

### Google Wallet

1. **Issuer-Konto**: <https://pay.google.com/business/console> → *Google
   Wallet API* → Issuer-Konto anlegen (Firmenname "LeagueLedger"). Die
   **Issuer ID** (lange Zahl, oben in der Console) ist `GOOGLE_WALLET_ISSUER_ID`.
2. **Google-Cloud-Projekt**: In <https://console.cloud.google.com> ein Projekt
   wählen oder anlegen → *APIs & Services* → **Google Wallet API** aktivieren.
3. **Service Account**: *IAM & Admin* → *Service Accounts* → anlegen (z. B.
   `leagueledger-wallet`, keine Projektrollen nötig) → *Keys* → *Add key* →
   *JSON*. Die heruntergeladene JSON-Datei ist
   `GOOGLE_WALLET_SERVICE_ACCOUNT_JSON`.
4. **Service Account im Issuer freischalten**: Pay & Wallet Console → *Users*
   (bzw. *Benutzer*) → die E-Mail des Service Accounts
   (`...@...iam.gserviceaccount.com`) als *Developer* einladen.
5. Solange Google das Issuer-Konto nicht für die Öffentlichkeit freigegeben hat
   (*Publishing access* in der Console beantragen), können nur die in der
   Console eingetragenen Testkonten Pässe speichern. Für die Freigabe will
   Google Screenshots des "In Google Wallet speichern"-Buttons sehen.

Google bekommt erst Daten, wenn jemand auf "In Google Wallet speichern" klickt.
Danach schickt LeagueLedger geänderte Punkte per `PATCH` an Google (nur wenn
das Objekt existiert; sonst passiert nichts).

## Werte in 1Password

Vault **k8s-smithers**, Item **leagueledger/leagueledger-secrets**: je ein Feld
mit genau diesem Namen anlegen.

| Feld | Inhalt |
|------|--------|
| `APPLE_PASS_TYPE_ID` | z. B. `pass.net.leagueledger.wallet` |
| `APPLE_TEAM_ID` | Team ID aus dem Developer-Konto |
| `APPLE_PASS_CERT_PEM` | `pass.pem` |
| `APPLE_PASS_KEY_PEM` | `pass.key` |
| `APPLE_PASS_KEY_PASSWORD` | nur falls der Schlüssel verschlüsselt ist, sonst weglassen |
| `APPLE_WWDR_CERT_PEM` | `wwdr.pem` |
| `GOOGLE_WALLET_ISSUER_ID` | Issuer ID aus der Pay & Wallet Console |
| `GOOGLE_WALLET_SERVICE_ACCOUNT_JSON` | Inhalt der JSON-Schlüsseldatei |

PEM-Dateien und JSON haben Zeilenumbrüche. Am einfachsten base64-kodiert in
1Password ablegen, das versteht LeagueLedger direkt:

```bash
base64 -w0 pass.pem   # macOS: base64 -i pass.pem
```

Ebenso funktionieren der Originaltext oder eine Zeile mit `\n` statt
Zeilenumbrüchen. Ein Wert, der sich nicht lesen lässt, schaltet nur die
betroffene Wallet aus; im Log steht dann der Name der Variable, nie ihr Wert.

Danach in `k8s-cluster-state`, Datei
`apps/leagueledger/prod/leagueledger-externalsecret.yaml`, für jedes Feld einen
Eintrag unter `data:` ergänzen (`secretKey` und `property` = Feldname).
**Reihenfolge beachten:** erst die Felder in 1Password anlegen, dann die
ExternalSecret erweitern; ein fehlendes Feld lässt die ganze ExternalSecret
scheitern. Die App liest das Secret per `envFrom`, ein Neustart der Pods
genügt. Optionale Felder, die leer bleiben (`APPLE_PASS_KEY_PASSWORD`), nicht in
die ExternalSecret aufnehmen.

## Technik

* Tabellen `wallet_passes` und `wallet_pass_registrations` (Migration
  `0018_wallet_passes`). Alles liegt in der Datenbank, deshalb funktioniert es
  mit mehreren Replikas.
* `.pkpass`: `pass.json`, Bilder (aus `app/static/images/logos/emblem.png` mit
  Pillow erzeugt), `manifest.json` mit SHA-1 jeder Datei und eine abgetrennte
  PKCS#7-Signatur (Pass-Zertifikat + WWDR G4), erzeugt mit `cryptography`.
* PassKit-Webservice unter `/wallet/apple/v1/...`: Geräte registrieren und
  abmelden, geänderte Seriennummern, aktueller Pass (`If-Modified-Since`),
  Log. Jeder Pass hat ein eigenes `authenticationToken`.
* Google: "In Google Wallet speichern" ist ein RS256-JWT mit `GenericClass`
  (`<issuer>.leagueledger_pass_v1`) und `GenericObject` (`<issuer>.<serial>`).
* Nach dem Veröffentlichen von Ergebnissen (Quizmaster-Formular und
  Ergebnis-Webhook) rechnet ein Hintergrund-Thread die Pässe der Liga neu und
  benachrichtigt Apple-Geräte und Google nur bei echten Änderungen.
* Farben: Hintergrund Forest `#123c30`, Schrift Creme `#fffcef`, Beschriftungen
  Gold `#f5c067` (wie die Seite).
