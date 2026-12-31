"""Words that say how somebody talks to an assistant, not what about: greetings,
thanks, what to do with a text or with code. Few notes may have one, and it is still no
sign that a note is meant (`recall.py`). English and Italian; in another language these
count like any word."""

from __future__ import annotations

_ENGLISH = """
a about above absolutely across actually add added adding adjust after again against
ago alas all almost along already alright also although always am amazing among an and
another answer any anybody anyone anything anywhere applied apply approach approaches
are argument around as ask asked asking at away awesome back bad basically be because
been before begin behavior behaviour behind being believe below beside besides better
between beyond big bit both bottom break brief briefly brilliant bring broken but by
bye call called calling came can cannot certainly change changed changes check cheers
choice choose class claude classes clean cleanup clear clearer close code combine come
commit commits concise continue convert cool copy correct could course create day days
debug decide decrease definitely delete describe despite did difference different do
does doesn doing don done double down draft during each easier easy edit either else
end enough error even ever every everybody everything everywhere exactly example
excellent exclude expand explain extra extract fail failed fantastic far fast faster
feel few file files fill final find fine finish first fix fixed fixes fixing follow
for forget forgot form found friendly from full function functions further gave
generate generated get getting give glad go goes going gone gonna good got great guess
had half hang happen happened happy hard has have having he hello help her here hey hi
highlight him his hm hmm hold honestly hope hopefully how however huh i idea if ignore
implement implementation improve in include increase indeed inspect instead
interesting into investigate is isn it its itself join just keep kind know last late
later latest least leave left lengthen less let lets lgtm like line lines lint linter
list little ll long longer look looked looking looks lot lovely made make makes many
maybe me mean means meant meanwhile merge message method methods might mine minute
missing more morning most move moved moves moving much must my myself nah name near
need needed needs never new next nice night no nobody nope not nothing now number
obviously odd of off often ok okay old on once one ones only oops open optimize option
options or order other others otherwise ouch our out over own paragraph parameter part
paste pasted per perfect perhaps pick please pls plz point polish possible pretty
previous previously print probably problem proceed push put question quick quicker
quickly quite ran rather re read ready real really rebase redo reduce refactor remove
removed removing rename repeat rephrase replace report reported reports rest result
return revert review reword rewrite right run same save say saying says second seconds
see seem seems send sending sent sentence set several shall she ship short shorten
shorter should show showed shown shows side simple simpler simplify since skip slow
slower small so some somebody someone something sometimes somewhere soon sorry sort
sound sounds split start started step steps still stop strange such summarize summary
suppose sure take talk tell terrible test text than thank thanks that the their them
themselves then there therefore these they thing things think third this those though
three through thx tidy time to today together told tomorrow too took top total toward
towards translate tried try trying turn twice two ty typo under understand undo unless
until up update updated updates us use used using usually variable variables ve
verbose very wait waiting wanna want wants was way ways we weird well went were what
whatever when where whether which while who whole whom whose why will wish with within
without won wonderful word words work worked working works would wow write wrong
wrongly yay yeah year yep yes yesterday yet you your yourself yup
"""
_ITALIAN = """
abbastanza adesso aggiorna aggiungere aggiungi aiutami aiuto alcuni alla alle allora
altra altre altri altro anche ancora andiamo apri aspetta attimo avanti avere bene
bravissimo bravo breve buon buona buonanotte buonasera buongiorno buono cambia
cambiare cancella capito certamente certo che chi ciao ciascuno cioè ciò classe codice
come comunque con continua continuare controlla copia correggi correggilo corretto
corto cosa così crea credo cui da dai dal dalla dammi davvero degli dei del della
delle dentro deve devi devo di dice dimmelo dimmi dire dividi dobbiamo domanda domande
domani dopo dove due durante e ecc eccellente ecco ed elimina era errore esattamente
esatto esempio essere fa facciamo fai fallo fammelo fammi fantastico fare fatto favore
file finalmente finito forse fra frase funziona funzionano funzione giorno giusto già
gli grazie guarda guardiamo ha hai hanno ho i idea ieri il in infine iniziamo inoltre
insieme invece io la lascia lavoro le leggi lei lista lo loro lui ma magari mai male
mancare mandami meglio meno mentre metodo metti mi mia mille mio modifica modificare
modifiche modo molto mostra mostrami ne nella nessuno niente no noi non nostro nulla
nuovo o oggi ogni ok oppure opzione ora ottimo ovviamente parola parte pensi penso per
perché perfetto però piccolo più poco poi possiamo posso potrebbe potresti preferisco
prego prima primo problema problemi procedere procedi prossimo prova provare proviamo
proviamolo puoi pure purtroppo può qua qual qualche qualcosa qualcuno quale quali
quando quanti quanto quasi quella quelle quelli quello questa queste questi questo qui
quindi realmente resto richiesta riga righe rileggi rimuovere rimuovi rinomina ripeti
ripeto riprendi riprova riscrivere riscrivi riscrivilo rispondi risposta salva
sbagliato scegli scritto scrivere scrivi scusa se secondo sei sembra semplice
semplicemente sempre senza si sia sicuro solo soluzione sono sopra sotto spiega
spiegamelo spiegami spiegare spiegarmelo sposta stai stamattina stasera stesso sto su
subito sugli sul sulla suo sì tanto te testo togli torna torniamo tra traduci
traducilo tre troppo tu tutte tutti tutto un una unisci uno va vai vanno variabile
vedere vedi vediamo veramente vero versione verso vi voglio volta vorrei vuoi è
"""

PLAIN_WORDS = frozenset(_ENGLISH.split()) | frozenset(_ITALIAN.split())
