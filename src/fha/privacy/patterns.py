import re
from datetime import date

IC_RE = re.compile(r"(?<![\d\w/])(\d{2})(\d{2})(\d{2})[\s-]?(\d{2})[\s-]?(\d{4})(?![\d\w/])")
PASSPORT_RE = re.compile(r"(?<![\w/])[AHK]\d{8}(?![\w/])")
TOKEN_OR_TEXT = r"(?:\[[A-Z_]+(?:_[A-Z0-9]+)?\]|[^\n\d])"
LABEL_NOISE = r"(?:[^\w/\n]|l|O){0,3}"
PHONE_NOISE = r"(?:[^\w/\n]|[A-Za-z]){0,2}"
NOT_DECIMAL = r"(?![\d])(?![.,]\d)"


def noisy_digits(least: int, most: int, noise: str = LABEL_NOISE) -> str:
    return rf"\d(?:{noise}\d){{{least - 1},{most - 1}}}"


ID_LABEL_RE = re.compile(rf"(?i:(?<![\w/])(?:NRIC|I/C|IC|1C|lC|ID|K/P|MyKad|Passport)(?:\s*No\.?)?\s*[:;,.#)\]]?\s*)(?P<value>[A-Z]?{noisy_digits(8, 14)})(?![\d])")
NOISY_IC_RE = re.compile(r"(?<![\w/.,])\d{6}[^\w\n/]{0,2}\d{2}[^\w\n/]{0,2}\d{4}(?![\w/]|[.,]\d)")
PHONE_LABEL_RE = re.compile(rf"(?i:(?<!\w)(?:Tel|Phone|HP|H/P|Fax|Mobile|Mob|call|Contact|Hubungi)\b{TOKEN_OR_TEXT}{{0,40}}?)(?P<value>\+?{noisy_digits(7, 13, PHONE_NOISE)}){NOT_DECIMAL}")
PLUS_PHONE_RE = re.compile(rf"(?<![\w+])\+\s?(?:\d{{1,4}}[^\w\n/]{{0,2}}\n\s?{noisy_digits(5, 10, PHONE_NOISE)}|{noisy_digits(7, 13, PHONE_NOISE)}){NOT_DECIMAL}")
LOCAL_PHONE_RE = re.compile(r"(?<![\w/.,-])0\d{1,2}[\s-]?\d{3,4}[\s-]?\d{3,4}(?![\w/]|[.,]\d)")
BANK_LABEL_RE = re.compile(rf"(?i:(?<!\w)(?:Bank|A/C|A/G|AIC|Acct|Account)\b[^\n\d]{{0,15}}?)(?P<value>{noisy_digits(6, 18)}){NOT_DECIMAL}")
LONG_NUMBER_RE = re.compile(r"(?<![\w/.,:-])(?!\d{4}-\d\d-\d\d|\d\d-\d\d-\d{4})\d(?:[ \t-]?\d){9,17}(?![\w/:]|[.,]\d)")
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
NAME_WORD = r"(?:(?>[A-Z][A-Za-z'\-]+)(?!:)|[A-Z]\.|bin|binti|bt\.?|b\.|a/l|a/p|al|ap|@)"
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
CAP_WORD = r"(?>[A-Z][A-Za-z'\-]+)"
SON_OF = r"(?:bin|binti|bte|a\s?/\s?[lI1]|a\s?/\s?p|al|ap)"
TOKEN_WORD = r"\[[A-Z_]+(?:_[A-Z0-9]+)?\]"
PATRONYMIC_RES = (
    re.compile(rf"(?<![\w\]])(?P<name>(?:{CAP_WORD}[ \t]+){{0,2}}{CAP_WORD}[ \t]+{SON_OF}[ \t]+{CAP_WORD}(?:[ \t]+{CAP_WORD}){{0,2}})"),
    re.compile(rf"(?<![\w\]])(?P<name>(?:{CAP_WORD}[ \t]+){{0,2}}{CAP_WORD})(?=[ \t]+{SON_OF}[ \t]+{TOKEN_WORD})"),
    re.compile(rf"{TOKEN_WORD}[ \t]+{SON_OF}[ \t]+(?P<name>{CAP_WORD}(?:[ \t]+{CAP_WORD}){{0,2}})"),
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
    if not words or len(words) > 6 or re.search(r"[&\d]", name) or max(len(w) for w in words) < 2:
        return False
    if any(w.lower() in ORG_WORDS for w in words):
        return False
    if all(w.lower() in vocabulary for w in words):
        return False
    return all(w[0].isupper() for w in words)
