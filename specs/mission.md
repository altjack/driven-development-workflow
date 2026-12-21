# Mission

## Cos'è

`xreview` fa giudicare il lavoro di un agente di coding da un modello di un altro
provider, dopo che i check deterministici del progetto sono passati. Restituisce un
verdetto JSON e un exit code utilizzabili da un agente, da un hook o dalla CI.

## Perché esiste

Gli agenti di oggi pianificano, scrivono e si auto-revisionano da soli. Un modello che
rivede il proprio lavoro tende però a condividerne i punti ciechi. `xreview`
aggiunge due cose:

1. un gate deterministico: i check del progetto devono passare prima di spendere una review;
2. un secondo parere indipendente, da un'altra famiglia di modelli, in sola lettura.

## Cosa non fa

- Non orchestra autore, piano o gate: lo fa l'agente in cui si lavora.
- Non scrive file nel repository consumer e non crea commit.
- Non gestisce fallback tra modelli: un errore del provider è `error`, e decide chi chiama.

## Regole

- Lo stato (`accepted`, `needs_changes`) lo calcola il codice dalle severità dei finding.
- Il reviewer deve restituire l'hash del target. Se non coincide, il risultato non è mai un'approvazione.
- Segreti, chiavi e credenziali non vengono mai inviati al provider.
- Un prompt oltre il budget viene rifiutato, mai troncato.

## Storia

Fino al commit `24e7e19` questo repository conteneva `feature-flow`, un runner
deterministico a quattro gate (requirements, plan, code, validation) con autore e
reviewer per gate, ledger, fallback e commit automatici. Nel dicembre 2026 è stato
ridotto a `xreview`, perché gli agenti coprono ormai l'orchestrazione e il valore
distintivo restava la review cross-provider.
