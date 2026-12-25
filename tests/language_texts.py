"""Made-up letters and notes in nineteen languages, for the tests of who reads what.

Three or more texts per language, each longer than the identifier's window of 120 characters. Every text
is invented here; none is taken from a publication.
"""

from __future__ import annotations

# The four languages a Scandinavian pack reads.
SCANDINAVIAN: dict[str, tuple[str, ...]] = {
    "nb": (
        "Vi har mottatt søknaden din og kommer til å behandle den i løpet av de neste ukene. Du får svar i posten så "
        "snart saken er avgjort, og du trenger ikke å gjøre noe mer nå.",
        "Husk å ta med gyldig legitimasjon når du henter pakken. Butikken er åpen hver dag fra klokka ni, men på "
        "lørdager stenger de allerede klokka tre om ettermiddagen.",
        "Regningen må betales innen fjorten dager. Hvis du har spørsmål om beløpet, kan du ringe oss mellom ti og to, "
        "eller skrive til kontoret som står øverst i dette brevet.",
    ),
    "nn": (
        "Vi har fått søknaden din og kjem til å sjå på han dei neste vekene. Du får svar i posten så snart saka er "
        "avgjord, og du treng ikkje gjere noko meir no.",
        "Hugs å ta med gyldig legitimasjon når du hentar pakken. Butikken er open kvar dag frå klokka ni, men på "
        "laurdagar stengjer dei allereie klokka tre om ettermiddagen.",
        "Eg skriv til deg fordi me ikkje har høyrt noko frå skulen. Kan du seie frå kva dag møtet skal haldast, slik "
        "at heile familien får høve til å vere med?",
    ),
    "da": (
        "Vi har modtaget din ansøgning og behandler den i løbet af de næste uger. Du får svar med posten, så snart "
        "sagen er afgjort, og du behøver ikke at gøre mere lige nu.",
        "Husk at tage gyldig legitimation med, når du henter pakken. Butikken har åbent hver dag fra klokken ni, men "
        "om lørdagen lukker de allerede klokken tre om eftermiddagen.",
        "Regningen skal betales inden fjorten dage. Hvis du har spørgsmål til beløbet, kan du ringe til os mellem ti "
        "og to eller skrive til det kontor, der står øverst i brevet.",
    ),
    "sv": (
        "Vi har tagit emot din ansökan och kommer att behandla den under de närmaste veckorna. Du får svar med posten "
        "så snart ärendet är avgjort, och du behöver inte göra något mer nu.",
        "Kom ihåg att ta med giltig legitimation när du hämtar paketet. Butiken har öppet varje dag från klockan nio, "
        "men på lördagar stänger de redan klockan tre på eftermiddagen.",
        "Räkningen ska betalas inom fjorton dagar. Om du har frågor om beloppet kan du ringa oss mellan tio och två, "
        "eller skriva till kontoret som står högst upp i brevet.",
    ),
}

# Languages it doesn't read: the ones with a pack of their own, and near relatives and neighbours without one.
OTHERS: dict[str, tuple[str, ...]] = {
    "de": (
        "Wir haben Ihren Antrag erhalten und werden ihn in den nächsten Wochen bearbeiten. Sie bekommen Post von uns, "
        "sobald die Sache entschieden ist, und müssen jetzt nichts weiter tun.",
        "Bitte bringen Sie einen gültigen Ausweis mit, wenn Sie das Paket abholen. Der Laden hat jeden Tag ab neun "
        "Uhr geöffnet, am Samstag schließt er aber schon um drei.",
        "Die Rechnung ist innerhalb von vierzehn Tagen zu bezahlen. Wenn Sie Fragen zum Betrag haben, rufen Sie uns "
        "zwischen zehn und zwei Uhr an oder schreiben Sie an das Büro.",
    ),
    "en": (
        "We have received your application and will deal with it over the next few weeks. You will get an answer by "
        "post as soon as the matter is settled, and there is nothing more to do now.",
        "Please bring a valid document when you pick up the parcel. The shop is open every day from nine, but on "
        "Saturdays they close as early as three in the afternoon.",
        "The bill has to be paid within fourteen days. If you have a question about the amount, call us between ten "
        "and two, or write to the office named at the top of this letter.",
    ),
    "es": (
        "Hemos recibido su solicitud y la estudiaremos durante las próximas semanas. Recibirá una respuesta por "
        "correo en cuanto se resuelva el asunto, y ahora no tiene que hacer nada más.",
        "Recuerde traer un documento válido cuando recoja el paquete. La tienda abre todos los días a las nueve, pero "
        "los sábados cierra ya a las tres de la tarde.",
        "La factura debe pagarse en un plazo de catorce días. Si tiene preguntas sobre el importe, llámenos entre las "
        "diez y las dos o escriba a la oficina.",
    ),
    "fr": (
        "Nous avons reçu votre demande et nous l'étudierons au cours des prochaines semaines. Vous recevrez une "
        "réponse par la poste dès que l'affaire sera réglée, sans rien faire de plus.",
        "Pensez à apporter une pièce valable quand vous viendrez chercher le colis. Le magasin ouvre tous les jours à "
        "neuf heures, mais le samedi il ferme déjà à trois heures.",
        "La facture doit être payée dans les quatorze jours. Si vous avez une question sur le montant, appelez-nous "
        "entre dix heures et deux heures ou écrivez au bureau.",
    ),
    "hu": (
        "Megkaptuk a kérelmét, és a következő hetekben foglalkozunk vele. Amint döntés születik az ügyben, levélben "
        "értesítjük, addig pedig semmi más teendője nincs.",
        "Kérjük, hozzon magával érvényes igazolványt, amikor átveszi a csomagot. Az üzlet minden nap kilenctől tart "
        "nyitva, de szombaton már délután háromkor bezár.",
        "A számlát tizennégy napon belül kell kifizetni. Ha kérdése van az összeggel kapcsolatban, hívjon minket tíz "
        "és két óra között, vagy írjon az irodának.",
    ),
    "it": (
        "Abbiamo ricevuto la sua domanda e la esamineremo nelle prossime settimane. Riceverà una risposta per posta "
        "appena la questione sarà risolta, e per ora non deve fare altro.",
        "Si ricordi di portare un documento valido quando ritira il pacco. Il negozio apre ogni giorno alle nove, ma "
        "il sabato chiude già alle tre del pomeriggio.",
        "La fattura va pagata entro quattordici giorni. Se ha domande sull'importo, ci chiami tra le dieci e le due "
        "oppure scriva all'ufficio indicato in alto nella lettera.",
    ),
    "pl": (
        "Otrzymaliśmy Pana wniosek i rozpatrzymy go w ciągu najbliższych tygodni. Odpowiedź przyjdzie pocztą, gdy "
        "tylko sprawa zostanie rozstrzygnięta, i na razie nie trzeba nic więcej robić.",
        "Proszę zabrać ważny dokument przy odbiorze paczki. Sklep jest czynny codziennie od dziewiątej, ale w soboty "
        "zamykają go już o trzeciej po południu.",
        "Rachunek trzeba zapłacić w ciągu czternastu dni. W razie pytań o kwotę proszę dzwonić między dziesiątą a "
        "drugą albo napisać do biura podanego na górze listu.",
    ),
    "pt": (
        "Recebemos o seu pedido e vamos analisá-lo nas próximas semanas. Receberá uma resposta pelo correio assim que "
        "o assunto estiver resolvido, e por agora não precisa de fazer mais nada.",
        "Não se esqueça de trazer um documento válido quando vier buscar a encomenda. A loja abre todos os dias às "
        "nove, mas aos sábados fecha já às três da tarde.",
        "A fatura deve ser paga no prazo de catorze dias. Se tiver dúvidas sobre o valor, ligue-nos entre as dez e as "
        "duas ou escreva para o escritório.",
    ),
    "vi": (
        "Chúng tôi đã nhận được đơn của bạn và sẽ xem xét trong vài tuần tới. Bạn sẽ nhận được câu trả lời qua bưu "
        "điện ngay khi việc này được giải quyết, bây giờ không cần làm gì thêm.",
        "Xin nhớ mang theo giấy tờ còn hiệu lực khi đến nhận gói hàng. Cửa hàng mở cửa mỗi ngày từ chín giờ, nhưng "
        "thứ bảy thì đóng cửa sớm lúc ba giờ chiều.",
        "Hóa đơn phải được thanh toán trong vòng mười bốn ngày. Nếu có câu hỏi về số tiền, hãy gọi cho chúng tôi từ "
        "mười giờ đến hai giờ hoặc viết thư cho văn phòng.",
    ),
    "nl": (
        "Wij hebben uw aanvraag ontvangen en zullen die in de komende weken behandelen. U krijgt antwoord met de post "
        "zodra de zaak is afgerond, en u hoeft nu verder niets te doen.",
        "Vergeet niet een geldig bewijs mee te nemen als u het pakket ophaalt. De winkel is elke dag open vanaf negen "
        "uur, maar op zaterdag sluiten ze al om drie uur.",
        "De rekening moet binnen veertien dagen worden betaald. Als u vragen heeft over het bedrag, kunt u ons bellen "
        "tussen tien en twee of schrijven naar het kantoor.",
    ),
    "nds": (                                             # Low German
        "Wi hebbt dien Andrag kregen un kiekt em uns in de nächsten Weken an. Du kriggst Post vun uns, wenn de Saak "
        "klaar is, un du bruukst nu nix wieder to doon.",
        "Vergeet nich dien Utwies mittobringen, wenn du dat Paket afhaalst. De Laden hett jeden Dag vun Klock negen "
        "an apen, man an'n Sünnavend maakt se al Klock dree to.",
        "De Reken mutt binnen veerteihn Daag betahlt warrn. Wenn du Fragen to dat Geld hest, denn kannst du uns "
        "twüschen Klock tein un twee anropen oder an dat Büro schrieven.",
        "Güstern sünd wi mit de Kinner an'n Diek ween. Dat Water weer noch koolt, man de Sünn hett schient, un na'n "
        "Middag geev dat Koken un Kaffee bi Grootmudder in'n Goorn.",
    ),
    "is": (
        "Við höfum tekið á móti umsókninni þinni og munum fara yfir hana á næstu vikum. Þú færð svar í pósti um leið "
        "og málið er afgreitt og þarft ekki að gera neitt meira núna.",
        "Mundu að hafa gild skilríki með þér þegar þú sækir pakkann. Búðin er opin alla daga frá klukkan níu, en á "
        "laugardögum er henni lokað strax klukkan þrjú síðdegis.",
        "Reikninginn þarf að greiða innan fjórtán daga. Ef þú hefur spurningar um upphæðina getur þú hringt í okkur "
        "milli tíu og tvö eða skrifað skrifstofunni.",
    ),
    "fo": (                                              # Faroese
        "Vit hava fingið umsókn tína og fara at viðgera hana komandi vikurnar. Tú fært svar við postinum, so skjótt "
        "sum málið er avgjørt, og tú nýtist ikki at gera meira nú.",
        "Minst til at hava samleikaprógv við tær, tá ið tú heintar pakkan. Handilin er opin hvønn dag frá klokkan "
        "níggju, men leygardag lata teir aftur longu klokkan trý.",
        "Rokningin skal gjaldast innan fjúrtan dagar. Hevur tú spurningar um upphæddina, kanst tú ringja til okkara "
        "millum tíggju og tvey ella skriva til skrivstovuna.",
    ),
    "af": (
        "Ons het jou aansoek ontvang en sal dit in die volgende weke hanteer. Jy sal per pos 'n antwoord kry sodra "
        "die saak afgehandel is, en jy hoef nou niks verder te doen nie.",
        "Onthou om 'n geldige bewys saam te bring wanneer jy die pakkie kom haal. Die winkel is elke dag van nege-uur "
        "af oop, maar op Saterdae maak hulle al om drie-uur toe.",
        "Die rekening moet binne veertien dae betaal word. As jy vrae oor die bedrag het, kan jy ons tussen tien en "
        "twee bel of aan die kantoor skryf wat bo-aan die brief staan.",
    ),
    "fi": (
        "Olemme saaneet hakemuksesi ja käsittelemme sen lähiviikkojen aikana. Saat vastauksen postissa heti kun asia "
        "on ratkaistu, eikä sinun tarvitse nyt tehdä mitään muuta.",
        "Muista ottaa voimassa oleva todistus mukaan, kun haet paketin. Kauppa on auki joka päivä yhdeksästä alkaen, "
        "mutta lauantaisin se suljetaan jo kolmelta iltapäivällä.",
        "Lasku on maksettava neljäntoista päivän kuluessa. Jos sinulla on kysyttävää summasta, voit soittaa meille "
        "kymmenen ja kahden välillä tai kirjoittaa toimistoon.",
    ),
}
