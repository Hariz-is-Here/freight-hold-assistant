import re
from datetime import date

IC_RE = re.compile(r"(?<![\d\w/])(\d{2})(\d{2})(\d{2})[\s-]?(\d{2})[\s-]?(\d{4})(?![\d\w/])")
PASSPORT_RE = re.compile(r"(?<![\w/])[AHK]\d{8}(?![\w/])")
EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+'-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}(?![\w-])")
NOT_BEFORE = r"(?<![\w/])(?<!\d[.,])"
NOT_AFTER = r"(?![\w/])(?![.,]\d)"
PHONE_RES = (
    re.compile(r"(?<![\w+])\+\d{1,3}[\s-]?\(?\d{1,4}\)?(?:[\s-]?\d){6,10}" + NOT_AFTER),
    re.compile(NOT_BEFORE + r"0\d{1,2}[\s-]?\d{3,4}[\s-]?\d{4}" + NOT_AFTER),
    re.compile(NOT_BEFORE + r"(?:\+?60|0)1\d{8,9}" + NOT_AFTER),
)
ADDRESS_RE = re.compile(
    r"(?<!\w)(?:No\.?\s*)?\d{1,4}[A-Z]?(?:-\d{1,4})?,?\s+"
    r"(?:Jalan|Jln\.?|Lorong|Lrg\.?|Persiaran|Lebuh|Lebuhraya|Taman|Tmn\.?|Kampung|Kg\.?|Lot|Batu)\b"
    r"[^\n]{0,90}?\b\d{5}\b(?:[ \t]+[A-Z][A-Za-z]+){0,3}(?:,[ \t]*[A-Z][A-Za-z]+(?:[ \t]+[A-Z][A-Za-z]+)?)?"
)
IC_STATE_CODES = set(range(1, 17)) | set(range(21, 60)) | set(range(60, 69)) | {71, 72} | set(range(74, 80)) | set(range(82, 94)) | {98, 99}

HONORIFICS = (
    r"Encik|En\.?|Puan|Pn\.?|Cik|Tuan|Tn\.?|Mr\.?|Mrs\.?|Ms\.?|Miss|Mdm\.?|Madam|Dato'?|Datuk|Datin|Dr\.?|Haji|Hj\.?|Hajah|Hjh\.?|Sdr\.?|Sdri\.?|Saudara|Saudari|Mister"
)
NAME_WORD = r"(?:[A-Z][A-Za-z'\-]+(?!:)|[A-Z]\.|bin|binti|bt\.?|b\.|a/l|a/p|al|ap|@)"
NAME_RUN = rf"{NAME_WORD}(?:[ \t]+{NAME_WORD}){{0,5}}"
HONORIFIC_RE = re.compile(rf"(?<!\w)(?:{HONORIFICS})[ \t]+(?P<name>{NAME_RUN})")
GREETING_RE = re.compile(
    rf"^[ \t]*(?:Dear|Hi|Hello|Hai|Helo|Salam|Assalamualaikum|Morning|Good (?:morning|afternoon|evening)),?[ \t]+(?:(?:{HONORIFICS})[ \t]+)?(?P<name>{NAME_RUN})[ \t]*[,!.:]?[ \t]*$",
    re.M,
)
SIGNOFF_RE = re.compile(
    r"^[ \t]*(?:Best regards|Kind regards|Warm regards|Regards|Rgds|Thanks(?: and| &) regards|Thanks|Thank you|TQ|Terima kasih|Sekian|Cheers|Sincerely|Yours sincerely|Yours faithfully|Salam hormat|Yang benar)[ \t]*[,.!]?[ \t]*(?P<same>[^\n]*)$",
    re.M | re.I,
)
LABEL_RE = re.compile(
    r"(?<!\w)(?i:Attn|Attention|Contact person|Contact|PIC|Nama|Name|Prepared by|Checked by|Approved by|Signed by|Signed|"
    r"Signed for[^:\n]{0,40}|Signature|Driver signature|Driver|Pemandu|Tandatangan|Received by|Diterima oleh|Collected by|"
    r"Handled by|Handler|Dikendalikan oleh|Officer|Pegawai|Declarant|Pengisytihar)"
    rf"[ \t]*[:\-]?[ \t]+(?:(?:{HONORIFICS})[ \t]+)?(?P<name>{NAME_RUN})",
)
ACCOUNT_RE = re.compile(r"(?<!\w)(?:Bank\s*)?(?:A/C|Acc(?:ount)?|Akaun)(?:\s*No\.?)?\s*[:#]?\s*(?P<value>\d[\d \-]{5,22}\d)(?!\d)", re.I)
VEHICLE_RE = re.compile(r"(?<!\w)(?:Vehicle|Lorry|Truck|Prime mover|Kenderaan|Plate|No\. pendaftaran)(?:\s*No\.?)?\s*[:#]?\s*(?P<value>[A-Z]{1,3}[ \t]?\d{1,4}[ \t]?[A-Z]{0,2})(?![\w])", re.I)

ORG_WORDS = frozenset(
    """
    sdn bhd berhad enterprise enterprises trading co ltd limited pte inc corp corporation plc gmbh llc pvt
    logistics logistic shipping line lines container containers maritime marine freight forwarding forwarder
    haulage hauler haulier transport trucking express cargo port ports terminal terminals westport northport
    customs kastam diraja jabatan department dept unit division section team desk office group services service
    operations ops accounts finance billing sales support documentation docs import imports export exports
    industries industry manufacturing electronics foods food supplies supply holdings international global
    worldwide asia pacific malaysia selangor klang bestari selat agency agencies authority ministry matrade miti
    """.split()
)


def valid_ic(match: re.Match) -> bool:
    yy, mm, dd, state = int(match.group(1)), int(match.group(2)), int(match.group(3)), int(match.group(4))
    try:
        date(2000 + yy, mm, dd)
    except ValueError:
        return False
    return state in IC_STATE_CODES


def looks_like_person(name: str, vocabulary: frozenset[str]) -> bool:
    words = [w for w in re.findall(r"[A-Za-z']+", name) if w.lower() not in ("bin", "binti", "bt", "b", "a", "l", "p", "al", "ap")]
    if not words or len(words) > 6:
        return False
    if any(w.lower() in ORG_WORDS for w in words):
        return False
    if all(w.lower() in vocabulary for w in words):
        return False
    return all(w[0].isupper() for w in words)
