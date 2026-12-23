# Riprendere il refactoring di NanoLab

## Prompt per il prossimo agente

> Lavora nel solo repository [Nanofaas/nanolab](https://github.com/Nanofaas/nanolab), sul branch `refactor/evolution-baseline-20261223`. Leggi integralmente `docs/testing/HANDOFF.md` e i riferimenti indicati. Riprendi dal lavoro già implementato. Primo obiettivo operativo: verificare la nuova BOM ufficiale e ripetere i confronti delle issue #156 e #157. Poi prosegui il refactoring evolutivo fino alla verifica finale dell'intero inventario. Esegui il codice e le prove, conserva i risultati e indica esplicitamente ciò che rimane bloccato. Rispondimi in italiano. NanoFaaS resta rigorosamente in sola lettura. Se occorre modificarlo fermati prima di intervenire e interpellami. Non fare push, modifiche remote o chiusure di issue senza una nuova autorizzazione.

## Punto di partenza

- Verifica radice, remoto, branch, stato e istruzioni in [CLAUDE.md](../../CLAUDE.md) e [CONVENTIONS.md](../../packages/nanolab/CONVENTIONS.md). Se il checkout è NanoFaaS, fermati prima di scrivere. Preserva il lavoro esistente. Nessun trasferimento, nuovo progetto, pubblicazione o risorsa a pagamento.
- Baseline originale `07cf32ad8fe8c041ce09e4750190c4aac4473b4e`, primo refactoring `f954a938e9ee3b76a000285e50334849d4120f09`, ultimo codice verificato `18b38bce410e715bc3b8149f28b66eea48f831fc`. Registra il nuovo HEAD prima di intervenire.
- Leggi [protocollo](evolution-20261223/protocol.md), [resoconto iniziale](evolution-20261223/report.md), [riuso](evolution-20261223/reuse.md), [inventario](evolution-20261223/traceability.md), [matrice congelata](evolution-20261223/traceability-matrix.jsonl) e [stato v3](evolution-20261223/final-v3-obligation-status.md). Sovrapponi i [risultati successivi](evolution-followup/README.md) per heap, metriche e CLI. I risultati v3 sono storici. Non sovrascrivere baseline, inventario o evidenze per far passare un controllo.
- La CI del branch e il ramo principale della piattaforma al controllo del passaggio puntavano a `4289bdbc71ba1de249883905021b5d097801fcda`. L'utente sta aggiornando la BOM. Non presumere che sia già disponibile. Controlla [la CI](../../.github/workflows/ci.yml), [setup](../../.github/actions/setup-workspace/action.yml) e [BOM ufficiale](https://github.com/Nanofaas/nanofaas/blob/main/bom.yaml) a una revisione immutabile. Non sostituire i pin con HEAD dei componenti o versioni scelte a mano per sbloccare una prova. Se la nuova BOM non è integrata nella CI, mantieni separati i risultati del pin CI e la verifica prospettica su BOM ufficiale. Concorda l'adozione del nuovo pin prima di cambiare la CI.

## Priorità dopo l'aggiornamento della BOM

Verifica che i commit della BOM contengano i seguenti merge con `git merge-base --is-ancestor MERGE REVISIONE_BOM` nelle copie complete del rispettivo componente. Se manca la storia recuperala nella copia isolata. Distingui un commit assente da un controllo impossibile.

| Componente | Merge verificato su GitHub | Scopo |
| --- | --- | --- |
| [Rust #47](https://github.com/Nanofaas/nanofaas-control-plane-rust/pull/47) | `c0fa248f68c657eff38a572dfa3ce71b0760aa7d` | Metriche e configurazione |
| [Java #439](https://github.com/Nanofaas/nanofaas-control-plane-java/pull/439) | `26805734010e7d3fb2001acb6c00f153e9a0b181` | Quattro gauge scheduler |
| [Rust #48](https://github.com/Nanofaas/nanofaas-control-plane-rust/pull/48) | `d49d6a269902ed5d978590f8e1f500d4d21bfd3f` | OpenAPI |

1. [#156](https://github.com/Nanofaas/nanolab/issues/156) — rileggi [applicabilità](evolution-followup/metrics.md), [confronto reale](evolution-followup/autoscale.json) e `docs/testing/observability-progress.md` nella revisione Rust. Prima erano 19 query obbligatorie senza dati. Dopo la correzione NanoLab, Java PASS con 70 query, Rust FAIL con 50 query eseguite, 20 inapplicabili di cui 7 obbligatorie e 12 lacune generiche. Non disattivare queste ultime. Verifica le eccezioni per runtime, moduli, OS e configurazione sul server identificato. Controlla nomi, tipi, etichette, disponibilità e semantica dei valori, inclusi scheduler e disattivazione. Non richiedere identità numerica di misure dinamiche. Verifica k6, repliche, soglie, snapshot, rilascio e assenza dei container. La parità riferita a monte su 14 configurazioni va distinta dalla prova del pilot.
2. [#157](https://github.com/Nanofaas/nanolab/issues/157) — leggi [risultati CLI](evolution-followup/cli-results.md) e [registratore](evolution-followup/cli-followup.md). Il client Java ha eseguito 19 task su entrambi i server verificati. Sette input identici, 14/18 output identici tra server e 15/18 prima/dopo per ciascuno. I 114 percorsi OpenAPI riguardano il solo comando 5. Java è il riferimento dichiarato nella PR Rust. A monte sono documentate 11 descrizioni build-metadata, due campi headers e un header 408 specifico di one-shot. Verifica gli esatti percorsi, valori e condizioni per i moduli realmente attivi. Non assumere che 14 sia il numero atteso per ogni build. Mantieni il diff integrale e separa la conformità motivata. Test negativi per campo obbligatorio, tipo, descrizione, estensione, eccezione imprevista o divenuta obsoleta. Non importare sorgenti interni del prodotto nei test. Le differenze di UUID e presenza di `containerRuntimeAdapter` restano un'indagine separata.
3. Heap JVM già PASS su due esecuzioni. Il candidato ha confermato tre ricevute, digest live, GC, dump, MAT e pulizia. Un errore k6 nel riscaldamento finale su 24.002, zero su 180.001 a regime. [Ricevuta](evolution-followup/heap-result-2.json). Rust ha rifiutato correttamente la sessione JVM con discovery iniettata, coppia BLOCKED. La probe storica contiene digest e revisione specifici. Verifica la nuova provenienza prima di ripeterla. Non indebolire il vincolo né pubblicare HPROF o contenuti sensibili.

## Ripartenza senza la macchina precedente

Tutti i percorsi assoluti nei log e nei programmi compressi sono storici. Non eseguire alla cieca i sequencer che li contengono. Ricrea ambienti, distribuzioni, immagini e directory temporanee. Servono un host locale autorizzato, Git, uv, Python 3.12 e, per l'infrastruttura, i prerequisiti della revisione ufficiale (JDK 25 per la vecchia BOM, Docker/Buildx/Compose, k6, toolchain Rust, Node e Minikube isolato dove richiesti). Non utilizzare credenziali reali nei fixture.

### Riproduzione offline delle evidenze dopo il sync

Da radice NanoLab in Bash, con un checkout completo. Il confronto storico stampa FAIL e deve riprodurre esattamente il JSON registrato. Questa verifica non avvia server.

```bash
set -euo pipefail
git remote get-url origin
git status -sb
git rev-parse HEAD
uv sync --locked --all-packages --all-groups --python 3.12
repo=$PWD
export PATH="$repo/.venv/bin:$PATH"
work=$(mktemp -d)
d=docs/testing/evolution-followup
python scripts/evolution-traceability.py --check
python scripts/evolution-cli-followup.py compare \
  "$d/cli-capture-installed-drain-java" "$d/cli-capture-installed-drain-rust" "$work/diff.json"
cmp "$work/diff.json" "$d/cli-comparison-installed-drain-java-rust.json"
env -u NANOFAAS_ROOT pytest -q --no-cov packages/nanolab/tests/{test_evolution_cli_followup.py,test_evolution_cli_output.py,test_evolution_traceability.py,test_soak_drain.py,tasks/loadtest/test_runtime_metrics.py,soak/test_heap_catalog.py}
mkdir "$work/baseline"
git archive 07cf32ad8fe8c041ce09e4750190c4aac4473b4e | tar -x -C "$work/baseline"
```

### Entrate esterne e pacchetto installato

Nella stessa shell, crea copie temporanee senza modificare checkout esistenti. Usa una nuova directory per ciascuna BOM. Il blocco seguente usa il pin CI. Per una verifica prospettica separata seleziona lo SHA ufficiale verificato e annotalo esplicitamente. I repository devono essere accessibili all'agente.

```bash
platform_rev=$(python -c 'import yaml; print(yaml.safe_load(open(".github/workflows/ci.yml"))["env"]["NANOFAAS_PLATFORM_REV"])')
[[ $platform_rev =~ ^[0-9a-f]{40}$ ]]
git clone --no-checkout https://github.com/Nanofaas/nanofaas.git "$work/platform"
git -C "$work/platform" checkout --detach "$platform_rev"
python - "$work" <<'PY'
from pathlib import Path
import re, subprocess, sys, yaml
work = Path(sys.argv[1])
sources = yaml.safe_load((work / "platform/bom.yaml").read_bytes())["sources"]
for key, repo in (("java", "control-plane-java"), ("rust", "control-plane-rust"),
                  ("functions", "functions"), ("sdks", "sdks")):
    row = sources[key]
    url = "https://github.com/Nanofaas/nanofaas-" + repo
    if row["git"].removesuffix(".git") != url or not re.fullmatch("[0-9a-f]{40}", row["rev"]):
        raise SystemExit(f"Review changed BOM entry for {key}")
    subprocess.run(["git", "clone", "--no-checkout", url, work/key], check=True)
    subprocess.run(["git", "-C", work/key, "checkout", "--detach", row["rev"]], check=True)
PY
git -C "$work/functions" submodule update --init --recursive
export NANOFAAS_FUNCTIONS_ROOT="$work/functions" NANOFAAS_SDKS_ROOT="$work/sdks"
export NANOFAAS_JAVA_ROOT="$work/java" NANOFAAS_PLATFORM_ROOT="$work/platform"
export ORG_GRADLE_PROJECT_nanofaasProtocolSdkDir="$work/sdks"
export ORG_GRADLE_PROJECT_nanofaasProtocolSdkRevision="$(git -C "$work/sdks" rev-parse HEAD)"
test "$(git -C "$work/functions/.nanofaas/sdk" rev-parse HEAD)" = "$ORG_GRADLE_PROJECT_nanofaasProtocolSdkRevision"
export GRADLE_USER_HOME="$work/gradle" CARGO_HOME="$work/cargo"
uv export --locked --all-packages --no-dev --no-editable --no-hashes --no-emit-workspace --output-file "$work/constraints.txt"
uv build --all-packages --out-dir "$work/wheels"
uv venv --python 3.12 "$work/installed"
uv pip install --python "$work/installed/bin/python" --constraint "$work/constraints.txt" "$work/wheels/"*.whl
(cd "$work" && env -u PYTHONPATH -u NANOFAAS_ROOT "$work/installed/bin/python" "$repo/scripts/smoke-installed-wheel.py")
```

- CI dalla radice con `env -u NANOFAAS_ROOT bash scripts/test-pure.sh`, poi `NANOFAAS_ROOT="$work/java" NANOFAAS_SDKS_ROOT="$work/functions/.nanofaas/sdk" pytest -c packages/nanolab/pyproject.toml packages/nanolab/tests -m nanofaas --cov-config=packages/nanolab/pyproject.toml --cov-append --cov-report=json:"$work/coverage.json"`. Esegui anche `python -m nanolab.devtools.quality` e i controlli correnti della CI per entrambi i pacchetti.
- Pilot da una directory esterna, in sequenza su Java e Rust. Usa `deployment-lifecycle-container`, `autoscaling-cycle-container`, `deployment-lifecycle-k8s` in quest'ordine. Per ciascun nome usa il basename Java con estensione YAML e il percorso assoluto Rust in [inputs](evolution-20261223/inputs) con suffisso `-rust.yaml`. Esempio nella shell preparata: `(cd "$work" && env -u PYTHONPATH NANOFAAS_ROOT="$work/platform" NANOLAB_WORKSPACE="$(mktemp -d "$work/run.XXXXXXXX")" "$work/installed/bin/nanolab" run autoscaling-cycle-container.yaml --environment local.yaml)`. Verifica precondizioni, nuove recipe e selezione esplicita sul piano prima del run. Per heap usa il root Java. Vedi [riproduzione](evolution-20261223/reproduce.md) per HTTP, isolamento Kubernetes e misure.
- CLI con distribuzioni nuove. Nella copia piattaforma segui il README ufficiale della revisione selezionata. Per la BOM storica esegui nello stesso builder locale `BUILDX_NO_DEFAULT_ATTESTATIONS=1 ./gradlew assembleRecipe -Precipe="recipes/cli-contract-$role.yaml"` per java e rust. Verifica identità dell'immagine funzione e copia integralmente ciascuna directory `build/recipes/cli-contract-$role` fuori dai sorgenti. Esporta a parte `bom.yaml`, `recipes/cli-contract-{java,rust}.yaml` e `platform-revision` con lo SHA della piattaforma. Nessuna build implicita durante il test.
- Usa come riferimento [sequencer storico](evolution-followup/cli-installed-drain-sequencer.py.gz) letto con `gzip -dc`. Ricrea il wrapper `bin/java` con symlink assoluto a `scripts/evolution-record-java-cli.py`, imposta JAVA_HOME temporaneo, PATH, NANOLAB_REAL_JAVA, NANOLAB_CLI_CAPTURE_INPUTS=1 e NANOLAB_CLI_EVIDENCE per run. Rimuovi PYTHONPATH e le variabili NANOFAAS_* dal processo. Usa `nanolab run cli-contract-container.yaml --environment local.yaml --profile-root "$profiles" --distribution "$report"`, aggiungendo `--cli-distribution "$java_report"` sul server Rust. Verifica prima porte 18080/18081 e nomi dei container. Durante il run esegui in parallelo `python scripts/evolution-process-identity.py "$workspace" "$report"` salvando stdout in un file JSON. Poi `python scripts/evolution-cli-followup.py capture "$NANOLAB_CLI_EVIDENCE" "$capture" "$identity_json"` e `compare` come sopra. Usa solo input senza segreti, controlla contenuti, hash, server attivo e pulizia indipendente.

## Criteri del goal ancora validi

- Il goal resta incompleto. Mantieni un solo progetto NanoLab. Cambi piccoli, reversibili e preceduti da un test che rileva il difetto. Una regola comune cambia in un solo punto. Confronta effetti, parametri, dipendenze, errori e durata delle risorse nei piani compilati. Generalizza dopo almeno due consumatori verificati e una decisione duplicata rimossa. Logica pura in funzioni, azioni in task, risorse con Sonata. Preserva visibilità, retry, selezione e journal. Rivedi immagini, RunK6Task, loadtest_composite e startup parziale dei campionatori. Copri timeout, cancellazione e fallimenti di acquisizione e rilascio. Rilascia solo risorse possedute in ordine inverso e conserva errore primario e secondari.
- CLI, TUI, Python e CI devono convergere sulle operazioni applicative installate. Preserva source, distribution e accesso external senza alterare server esterni. Distingui host e modalità EXTERNAL delle funzioni. Mantieni API pubblica minima, formati ufficiali, titoli TUI imperativi inglesi in sentence case senza punto o prefisso numerico e identità stabile per eventi. Prova anteprima, dashboard, compositi, dinamici, cleanup, titoli diversi e ripetuti, riordino, terminale stretto, skip ed errori. Nessuna riga pendente dopo l'evento conclusivo.
- Mantieni tutte le 55 righe congelate, 51 obbligatorie, con varianti, accessi e controlli inventario inclusi i percorsi offline motivati. Solo EXEMPT-ONE-SHOT ed EXEMPT-SOAK per E2E, con piani, fixture, componenti, fault e cleanup comunque obbligatori. Esperimenti in moduli dedicati, codice comune indipendente. PASS, FAIL e BLOCKED separati. Fallimenti e blocchi restano nel denominatore. Riporta coppie eseguite e conformi separatamente. Non propagare un pilota bloccato.
- Congela prima dei cambi normalizzazioni, campioni e tolleranze. Confronta prima/dopo per implementazione e Java/Rust a parità di funzioni, moduli, ambiente, input e carico. Verifica provenienza, HTTP, payload, callback, readiness, retry, timeout, metriche, artefatti e teardown. Due exit code zero non bastano. Conserva evidenze grezze depurate, digest e comandi in una nuova directory. Distingui correzioni upstream e cambi NanoLab con prove a parità di BOM.
- Usa le tre rilevazioni deterministiche del protocollo, includendo codice nuovo e spostato. Obiettivi su righe duplicate −30%, funzioni con CC > 15 −30%, massimo −20%, SLOC aree ridondanti −10%. Riporta assoluti, denominatori e delta, motivando scostamenti. Nessun calo di copertura, nuovo ciclo, errore, violazione TUI o regressione oltre il margine di mediana, p95 e throughput. CI rapida solo per rischi dimostrati con test negativo. Separa infrastruttura. Dopo l'ultima modifica riesegui la matrice obbligatoria sul candidato, verifica diff e checkout esterni. Segnala separatamente difetti di piattaforma con riproduzione diretta e via NanoLab, impatto e rimedio minimo. Dichiara completato solo con miglioramento strutturale misurato e tutte le prove obbligatorie conformi.
