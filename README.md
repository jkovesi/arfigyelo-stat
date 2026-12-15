# arfigyelo-stat

Napi árgyűjtés és kategóriastatisztika a GVH Árfigyelő ([arfigyelo.gvh.hu](https://arfigyelo.gvh.hu)) nyilvános adataiból.
Nem márkákat követ, hanem a rendeletben rögzített **terméktípusokat** (161 kategória, pl. „UHT tej dobozban, 2,8%”, „Fehér kenyér, cipó és vekni”).

## Mit csinál

Naponta egyszer (GitHub Actions):

1. **Gyűjtés**: `python -m arfigyelo.collect`
   - mind a 161 levélkategória összes terméke, láncszintű árakkal (~16 000 termék, ~25 000 ár, ~420 API-hívás, néhány perc)
   - `data/raw/ÉÉÉÉ/HH/ÉÉÉÉ-HH-NN.csv.gz`: egy sor egy (EAN, lánc) pár aznapi normál, akciós és törzsvásárlói ára, egységárral
   - `data/products.csv`: terméktörzs, `data/categories.csv`: kategórialista
   - ha az adat hiányos (kevés kategória, termék vagy lánc), **nem ment semmit, és a futás elbukik**
2. **Statisztika**: `python -m arfigyelo.stats`
   - `data/stats/category_daily.csv`: kategóriánként min, P25, medián, P75, max, átlag egységár; a legolcsóbb lánc; az akciós és törzsvásárlói ajánlatok aránya; **árindex**
   - `data/stats/chain_daily.csv`: kategória × lánc: legolcsóbb ár és medián
3. **Commit** a `data/` mappába.

### Kétféle mutató

| | Mit mér | Mire jó |
|---|---|---|
| **Árszint** (`median`, `p25`, `min`) | Mennyibe kerül ma a kategória | Hírlevél: „1 l UHT tej ma: 315 Ft (legolcsóbb 199 Ft, Spar)” |
| **Árindex** (`index`, `change_pct`) | Láncolt Jevons-index (mértani átlag) csak azokon a (termék, lánc) párokon, amelyek tegnap és ma is szerepeltek | Valódi drágulás; nem torzítja, ha egy olcsó terméket kivezetnek vagy egy újat bevezetnek |

Az „effektív ár” a normál és az akciós egységár közül a kisebb. A törzsvásárlói ár csak `--with-loyalty` esetén számít bele.

## Beüzemelés

1. Hozz létre egy új GitHub-repót, és töltsd fel bele ezt a mappát.
2. **Settings → Actions → General → Workflow permissions:** „Read and write permissions” (különben a bot nem tud commitolni).
3. **Actions** fül → „Napi árgyűjtés” → **Run workflow**: az első futást kézzel indítsd el, és nézd meg a naplót.
4. Ezután minden nap 04:17 UTC-kor (05:17-kor Budapesten, télen) magától fut.

Ha egy futás elbukik, a GitHub alapból e-mailt küld róla.

## Grafikonos nézet

Az `index.html` egy böngészős app, ami a `data/stats/` fájlokból rajzol: árindex az összes kiválasztott kategóriára, és kategóriánként egy kártya (medián, P25–P75 sáv, legolcsóbb ár, láncok, táblázat). A kategóriák ki-be kapcsolhatók, a választást a link is tartalmazza.

GitHub Pages-en fut: **Settings → Pages → Source: Deploy from a branch → main / (root)**. Címe: `https://jkovesi.github.io/arfigyelo-stat/`. Mindig a repó legfrissebb adatait olvassa, így a napi gyűjtés után magától frissül.

## Helyi futtatás

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q                 # offline tesztek, a 2026-12-14-i valós tejadatokkal
python -m arfigyelo.collect         # éles gyűjtés -> data/
python -m arfigyelo.stats
```

## Tudnivalók az API-ról (2026. decemberi állapot)

- Nem hivatalosan dokumentált: a weboldal saját frontendje hívja (`/api/categories`, `/api/products-by-category/{id}`, `/api/product/{ean}`, `/api/search`, `/api/chain-stores`).
- **Egy lapon legfeljebb 48 terméket ad vissza**, akármekkora `limit`-et kérünk. A kliens a ténylegesen kapott darabszámmal lapoz. Ha a kért lapméret szerint lépne, a termékek kb. 40%-a kimaradna.
- Néha JSON helyett HTML-oldalt ad. A kliens ezt hibának veszi, és újrapróbálja.
- Csak a **mai** ár nyilvános. A régebbi adatok archiválódnak és nem kérdezhetők le, ezért a kimaradt nap elveszik.
- A kiírt ár az, amelyet a lánc üzleteinek 80%-ában alkalmaznak. Egyes boltokban lehet olcsóbb.
- Hivatalos tömeges letöltés: a lábléc „Napi termékadatok letöltése” linkje (napi Excel). Ha az API megváltozik, ez a tartalék adatforrás.

## Tárhely

A napi nyers fájl kb. 200–250 kB (gzip), ez évente kb. 80–90 MB, ami gitben még kényelmesen elfér. Ha nagyobb lesz, a nyers fájlok átköltözhetnek Supabase-be vagy GitHub Release-assetként tárolhatók, a statisztika marad a repóban.
