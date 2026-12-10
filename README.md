# Oikotie Vuokra-asuntojen seurantabotti

Telegram-botti, joka seuraa päivittäin Oikotiellä ilmoitettujen vuokra-asuntojen määrää koko Suomessa sekä Helsingissä, Turussa ja Tampereella.

## Ominaisuudet

- Automaattinen mittaus **joka päivä klo 12** (Europe/Helsinki)
- Tallentaa historian SQLite-tietokantaan
- Päivittäinen raportti muutoksineen (edelliseen mittaukseen verrattuna)
- Graafit: viikko / kuukausi / 6 kk / vuosi – kaupungittain tai kaikki yhdessä
- Yksityinen käyttö (whitelist Telegram-käyttäjätunnuksilla)
- Suunniteltu Railway-deploylle persistent volume -tuella

## Komennot

| Komento | Kuvaus |
|---------|--------|
| `/start` / `/help` | Ohje |
| `/status` / `/report` | Viimeisin mittaus + muutos |
| `/scrape` | Pakota uusi mittaus heti |
| `/graph [jakso] [kaupunki]` | Piirrä graafi |
| `/graphall [jakso]` | Kaikki kaupungit samassa kuvassa |

### Ajanjaksot

- `viikko` / `7` / `v`
- `kk` / `30` / `m` (oletus)
- `6kk` / `180`
- `vuosi` / `365`

### Kaupungit

- `helsinki` / `hki`
- `turku` / `tku`
- `tampere` / `tre`
- ilman parametria → koko Suomi

**Esimerkkejä:**
```
/graph viikko helsinki
/graph 6kk turku
/graphall kk
/graph
```

## Deploy Railwayhin

### 1. Luo botti
1. Avaa Telegram ja keskustele [@BotFather](https://t.me/BotFather) kanssa
2. Lähetä `/newbot` ja seuraa ohjeita
3. Kopioi bottitokeni

### 2. GitHub
1. Luo uusi repository
2. Lataa tämän kansion tiedostot (tai clone + push)

### 3. Railway
1. Mene [railway.app](https://railway.app) → New Project → GitHub Repo
2. Railway tunnistaa `Dockerfile`:n automaattisesti

### 4. Volume (tärkeä!)
1. Servicen asetuksista luo **Volume**
2. Mount path: `/data`
3. Koko: 0.1 GB riittää (data on kevyttä)

### 5. Ympäristömuuttujat

| Muuttuja | Pakollinen | Esimerkki | Kuvaus |
|----------|------------|-----------|--------|
| `TELEGRAM_BOT_TOKEN` | Kyllä | `123456:ABC...` | BotFather-token |
| `DATA_DIR` | Ei | `/data` | Tietokannan sijainti |
| `TIMEZONE` | Ei | `Europe/Helsinki` | Aikavyöhyke |
| `ALLOWED_USER_IDS` | Ei | `123456789` | Pilkulla erotetut Telegram-ID:t. Tyhjä = julkinen |
| `REPORT_CHAT_IDS` | Ei | `123456789` | Chatit, joihin päivittäinen raportti lähetetään |

### 6. Deploy
Paina Deploy. Botti alkaa ajaa päivittäistä mittausta klo 12.

## Paikallinen testaus

```bash
cp .env.example .env
# Laita TELEGRAM_BOT_TOKEN .env-tiedostoon

python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt

mkdir -p data
export DATA_DIR=./data

python bot.py
```

Testaa heti komennolla `/scrape`.

## Miten data haetaan

Botti lukee Oikotien hakusivun `<title>`-elementistä ilmoitusmäärän, esim.:

- `https://asunnot.oikotie.fi/vuokra-asunnot` → koko Suomi
- `https://asunnot.oikotie.fi/vuokra-asunnot/helsinki`
- `https://asunnot.oikotie.fi/vuokra-asunnot/turku`
- `https://asunnot.oikotie.fi/vuokra-asunnot/tampere`

Ei käytä virallista API:a (vaatii sopimuksen).

## Huomioita

- Oikotie voi vaihtaa sivurakennettaan → scraping voi rikkoutua. Tällöin päivitä `fetch_count`-funktio.
- Railway free-tierillä long-polling botti syö creditin kohtalaisen nopeasti. Luotettava 24/7-käyttö vaatii yleensä Hobby-planin ($5/kk).

## Lisenssi

Public domain / MIT – tee mitä haluat.
