# UX-Leitfaden: alles aus einem Guss

Gilt für Quizarium (Shop /kit, Redaktion, Pub-Abo), LeagueLedger und QuizzicalBeats.
Stand 2026-12-12. Referenz für Look und Ton ist www.kaufdeinquiz.com.
Diese Datei liegt identisch als `docs/ux-principles.md` in jedem Repo. Änderungen zuerst
in der gemeinsamen Fassung (Projektordner `ux-leitfaden/ux-principles.md`), dann in die Repos.

## Der Maßstab in einem Satz

Jemand, der das Produkt noch nie gesehen hat, steht um 23 Uhr mit dem Handy in einer dunklen
Kneipe und erreicht sein Ziel, ohne nachzudenken und ohne zu fragen.

## Für wen wir bauen

| Rolle | Will | Gerät | Braucht |
|---|---|---|---|
| Spieler | mitspielen, Tabelle sehen | Handy | null Erklärung, ein Tipp pro Schritt |
| Käufer | Quiz-Abend kaufen und sofort loslegen | Handy, dann Laptop | Vertrauen, ein Weg, kein Konto-Zwang |
| Quizmaster | Abend durchführen, Ergebnisse eintragen | Handy am Abend, Laptop davor | Tempo, große Flächen, nichts geht verloren |
| Wirt | dass der Abend voll wird | Handy | Klartext ohne Technik, "was ist als Nächstes dran" |
| Redaktion / Admin (Profi) | viel in kurzer Zeit erledigen | Laptop | Tastatur, Suche, Stapelaktionen, gemerkte Einstellungen |

Einsteiger und Profis bekommen dieselbe Seite. Der einfache Weg ist sichtbar, der schnelle
Weg (Tastatur, "Mehr", Stapelaktion) liegt eine Ebene dahinter und stört niemanden.

## Die 10 Prinzipien

1. **Ein Ziel pro Screen.** Jede Seite beantwortet genau eine Frage und hat genau einen
   Hauptbutton. Alles andere ist zweitrangig gestaltet oder hinter "Mehr".
2. **Direkt zum Ziel.** Nach Login, Kauf oder Speichern landet man dort, wo der nächste
   Handgriff passiert, nie auf einer Liste oder einem Profil. Klicks zählen: jeder Schritt,
   der keine Entscheidung des Nutzers braucht, fliegt raus.
3. **Keine Sackgassen.** Jeder Zustand (leer, Fehler, Erfolg, abgelaufen, 404, keine
   Berechtigung) sagt, was passiert ist, und bietet einen Button für den nächsten Schritt.
4. **Geführter Einstieg.** Wer neu ist, sieht höchstens drei nummerierte Schritte und immer
   nur den nächsten als Hauptbutton. Die Führung verschwindet, sobald sie erledigt ist.
5. **Mobile zuerst.** Entworfen für 360 px Breite und eine Hand. Tippflächen mindestens
   44 px, Hauptbutton auf langen Seiten als feste Leiste unten, Tabellen werden unter
   768 px zu Karten oder bekommen eine feste erste Spalte.
6. **Klartext statt Technik.** Keine internen Begriffe in der Oberfläche (Token, OAuth,
   Slug, Webhook, ID, Deploy, Feldnamen, Umgebungsvariablen). Wenn ein Fachbegriff sein
   muss, steht ein halber Satz Erklärung daneben.
7. **Nichts geht verloren.** Eingaben überleben Fehler, Reload und Zurück. Ungespeichertes
   warnt beim Verlassen. Absenden geht nur einmal (Button wird gesperrt und zeigt, was läuft).
8. **Ehrliche Rückmeldung.** Jede Aktion bekommt sofort eine sichtbare Antwort an der Stelle,
   an der sie ausgelöst wurde. Erfolg ist grün, Fehler rot, Hinweis neutral, und zwar überall
   gleich. Lange Vorgänge zeigen Fortschritt und überleben einen Reload.
9. **Gemerkt statt gefragt.** Letzte Auswahl (Liga, Pub, Sprache, Teamzahl, Spielart) ist
   vorbelegt. Sinnvolle Vorgaben (heute, letzte Liga) statt leerer Felder.
10. **Ein Gefühl.** Gleiche Wörter, gleiche Buttons, gleiche Meldungen, gleicher Ton in
    allen drei Produkten. Wer eines kennt, kann die anderen bedienen.

## Muster

### Seitenaufbau
- Überschrift sagt, was man hier tut ("Ergebnisse eintragen"), nicht, wo man ist ("Verwaltung").
- Darunter höchstens ein Satz. Dann der Inhalt, dann der Hauptbutton.
- Nebensachen (Teilen, Verlauf, Export, Einstellungen) in zugeklappte Bereiche unter dem Hauptinhalt.
- Navigation: höchstens 5 Einträge je Rolle, der Rest unter "Mehr". Menüpunkte, die für die
  Rolle nicht funktionieren, werden nicht angezeigt.

### Buttons
- **Genau ein Hauptbutton** pro Screen: gefüllt, Verb plus Ziel ("Ergebnisse veröffentlichen",
  "Quiz-Abend kaufen", "MP3 erstellen"). Nie "OK", "Absenden", "Weiter" ohne Ziel.
- Zweitaktionen als Umriss oder Textlink. Löschen und Widerrufen nie als Hauptbutton.
- Gesperrte Buttons sagen direkt darunter, warum ("Bitte AGB akzeptieren").
- Während des Absendens: gesperrt, Text wechselt ("Wird gespeichert …").
- Enter löst den Hauptbutton aus, in Tabellen springt Enter in die nächste Zeile.

### Formulare
- Sichtbares Label über jedem Feld, Platzhalter nur als Beispiel.
- Nur fragen, was jetzt nötig ist. Alles Optionale unter "Weitere Angaben".
- Fehler stehen rot direkt am Feld und sagen, wie es richtig geht. Der Fokus springt zum
  ersten Fehler. Bereits Eingegebenes bleibt stehen.
- Links und Namen statt IDs: Nutzer fügen eine URL oder einen Namen ein, das System findet die ID.

### Leere Zustände
Immer drei Teile: was hier später steht, warum es leer ist, Button zum ersten Schritt.
> Noch keine Quiz-Abende. Trag den ersten ein, dann steht hier die Tabelle. **[Ersten Abend eintragen]**

### Fehlermeldungen
Aufbau: was ist passiert, was kannst Du tun, Button. Keine Schuldzuweisung, keine Codes,
keine englischen Rohtexte, nie eine nackte Textseite.
> Der Link ist abgelaufen. Er gilt 15 Minuten und nur in dem Browser, in dem Du ihn
> angefordert hast. **[Neuen Link senden]**

Jedes Produkt hat eine gestaltete 404- und Fehlerseite mit Weg zurück.

### Erfolg und nächster Schritt
Nach jedem Abschluss: Bestätigung plus der eine logische Folgeschritt als Button.
> Ergebnisse sind veröffentlicht. **[Abend teilen]** · Gewinnerkarten drucken

Entwurf ist nicht Erfolg: "Entwurf gespeichert, noch nicht öffentlich. **[Veröffentlichen]**"

### Riskante Aktionen
Löschen, Widerrufen, Zusammenführen, Absagen, neues Geheimnis: immer mit Rückfrage, die
sagt, was genau passiert und ob es sich rückgängig machen lässt. Wo möglich "Rückgängig"
statt Rückfrage.

### Lange Vorgänge
Sofort sichtbarer Status, Fortschritt oder Schritte, Seite darf verlassen werden. Das
Ergebnis (Datei, Link) bleibt danach dauerhaft auf der Seite abrufbar.

### Für Profis
Suche oder Filter ab 10 Einträgen. Duplizieren statt neu anlegen. Strg+S speichert.
Stapelaktionen für Listen. Diese Wege sind zusätzlich, nie Voraussetzung.

## Ton

- Deutsch: immer **Du, Dein, Dir, Dich** groß. Nie "Sie". Gruppen mit "Ihr/Euch" groß.
- Kurz, direkt, wie Christian spricht. Sätze unter 15 Wörtern. Verben vorn.
- Sagen, was der Nutzer davon hat, nicht, was das System tut.
- Keine Ausrufezeichen-Ketten, keine Entschuldigungsfloskeln, kein "leider".
- Englisch ist Stammsprache der Inhalte. Englische Oberfläche: gleiche Regeln, "you", Satzanfang groß, sonst klein ("Build a round", nicht "Build A Round").
- Jede Oberfläche ist einsprachig. Nie Deutsch und Englisch gemischt auf einer Seite oder in einer Mail.

## Ein Wortschatz

| Sagen | Nicht sagen |
|---|---|
| Quiz-Abend (der) | Kit, Paket, Produkt |
| Quiz-Abend privat / gewerblich | öffentlich, Firmenquiz-Kit (nur für Altcodes) |
| Quiz-Code | Gutschein, Voucher, Kit-Code |
| Konto, Anmelden | Account, Login, Sign-in |
| Runde | Round, Set |
| Tabelle | Leaderboard, Ranking |
| Mein Pub | Venue, Mandant |
| Verbindung zu Spotify | Token, OAuth |
| Benachrichtigung an andere Systeme | Webhook (nur im Profi-Bereich, mit Erklärung) |
| Entwurf / veröffentlicht | Draft, Status 1 |

Englisch entsprechend: quiz night, quiz code, account, sign in, round, table, my pub.

## Aussehen

- Quelle der Wahrheit: `quizarium/design-tokens` (tokens.json). Farben, Schrift und Radien
  kommen von dort, nichts wird frei erfunden.
- Schrift: DM Serif Text für Überschriften, DM Sans für alles andere.
- Farben: Tannengrün `#123c30` (Hauptbutton, Kopf), Papier `#faf6e9` (Grund),
  Gelb `#f5c067` (Akzent, sparsam), Rostrot `#9c3d2b` (Zweitakzent),
  Erfolg `#245b32`, Fehler `#8a3925`, Info `#007caa`. Radius 5 px Felder, 8 px Flächen.
- Ein Logo: das der Website. Keine Varianten.
- **Ausnahme LeagueLedger für Spieler und Pub-Seiten:** dort gilt das Branding des Pubs
  (White-Label). Aufbau, Muster, Ton und Wortschatz dieses Leitfadens gelten trotzdem.
  Quizmaster-, Wirt- und Admin-Bereich bleiben neutral in unserer Gestaltung.
- QuizzicalBeats ist ein internes Werkzeug mit englischer Oberfläche: gleiche Muster und
  Farben, kein Zwang zur Website-Navigation.

## Prüfliste vor jedem Merge

1. Was ist das eine Ziel dieser Seite, und ist genau ein Hauptbutton zu sehen?
2. Auf 360 px geprüft: nichts läuft seitlich raus, Hauptbutton ohne Scrollen erreichbar oder fest unten?
3. Leer-, Fehler- und Erfolgszustand haben jeweils einen nächsten Schritt?
4. Doppelt absenden, Reload und Zurück ausprobiert: nichts doppelt, nichts verloren?
5. Fehler steht am Feld, Erfolg ist grün, Fehler rot?
6. Texte: Du groß, kein Technikwort, Wörter aus dem Wortschatz, eine Sprache?
7. Riskante Aktion hat Rückfrage?
8. Neuer Nutzer ohne Daten: sieht er, was er als Erstes tun soll?
9. Vorher/Nachher-Screenshot (Handy und Desktop) im PR.
10. Bezahlwege (Stripe-Checkout, Abo) unverändert und einmal durchgeklickt.
