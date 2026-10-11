"""Per-language settings for Indic translation. Adding a language = adding one LanguageSpec."""
import re
import unicodedata
from dataclasses import dataclass


def _is_sep(ch: str) -> bool:
    return not (ch.isalnum() or unicodedata.category(ch)[0] == "M")


def _literal(p: str) -> str:
    """Heading text as a regex: spaces between words stay \\s+, but around a separator like "/" they may be absent."""
    out = []
    for i, ch in enumerate(p):
        if ch.isspace():
            if out and out[-1] in (r"\s+", r"\s*"):
                continue
            j = i
            while j < len(p) and p[j].isspace():
                j += 1
            near = ((i > 0 and _is_sep(p[i - 1])) or (j < len(p) and _is_sep(p[j])))
            out.append(r"\s*" if near else r"\s+")
        else:
            out.append(re.escape(ch))
    return "".join(out)


@dataclass(frozen=True)
class LanguageSpec:
    key: str                      # matches Neon summaries.language ("tamil")
    name: str                     # "Tamil"
    native_name: str              # "தமிழ்"
    script: str                   # "Tamil"
    script_range: tuple[int, int]
    sentence_end: str             # "।" or "."
    key_idea_heading: str         # "Key Idea X of Y" template, with {x} and {y}
    learn_heading: str            # "What you'll learn"
    final_heading: str            # "Final Summary"
    polite_you: str
    script_example_right: str
    script_example_wrong: str
    avoid_use: tuple[tuple[str, str], ...] = ()   # (formal word, everyday word)
    leak_words: tuple[str, ...] = ()              # neighbouring-language words that must not appear

    def in_script(self, ch: str) -> bool:
        lo, hi = self.script_range
        return lo <= ord(ch) <= hi

    def format_key_idea(self, x, y) -> str:
        return self.key_idea_heading.format(x=x, y=y)

    def key_idea_regex(self) -> re.Pattern:
        # \d matches any Unicode digit, so १ / ௧ headings match too.
        parts = re.split(r"(\{x\}|\{y\})", self.key_idea_heading)
        groups = {"{x}": r"(?P<x>\d+)", "{y}": r"(?P<y>\d+)"}
        pattern = "".join(groups.get(p) or _literal(p) for p in parts)
        return re.compile(pattern)


_SPECS = [
    LanguageSpec(
        key="hindi", name="Hindi", native_name="हिन्दी", script="Devanagari",
        script_range=(0x0900, 0x097F), sentence_end="।",
        key_idea_heading="मुख्य विचार {y} में से {x}", learn_heading="आप क्या सीखेंगे",
        final_heading="अंतिम मुख्य विचार सारांश", polite_you="आप",
        script_example_right="आप कैसे हैं?", script_example_wrong="Aap kaise hain?",
        avoid_use=(("कदाचित", "शायद"), ("अर्थात", "यानी"), ("तात्पर्य", "मतलब"),
                   ("प्रतीत", "लगता है"), ("अनिवार्य", "ज़रूरी"), ("आवश्यकता", "ज़रूरत")),
    ),
    LanguageSpec(
        key="marathi", name="Marathi", native_name="मराठी", script="Devanagari",
        script_range=(0x0900, 0x097F), sentence_end=".",
        key_idea_heading="मुख्य विचार {x} / {y}", learn_heading="तुम्ही काय शिकाल",
        final_heading="अंतिम मुख्य विचार सारांश", polite_you="तुम्ही",
        script_example_right="तुम्ही कसे आहात?", script_example_wrong="Tumhi kase aahat?",
        avoid_use=(("तात्पर्य", "म्हणजे"), ("आवश्यकता", "गरज"), ("अनिवार्य", "गरजेचं")),
        leak_words=("है", "हैं", "नहीं", "और", "था", "थी", "रहा", "सकते", "के लिए", "में"),
    ),
    LanguageSpec(
        key="gujarati", name="Gujarati", native_name="ગુજરાતી", script="Gujarati",
        script_range=(0x0A80, 0x0AFF), sentence_end=".",
        key_idea_heading="મુખ્ય વિચાર {x} / {y}", learn_heading="તમે શું શીખશો",
        final_heading="અંતિમ મુખ્ય વિચાર સારાંશ", polite_you="તમે",
        script_example_right="તમે કેમ છો?", script_example_wrong="Tame kem cho?",
        avoid_use=(("આવશ્યકતા", "જરૂર"), ("તાત્પર્ય", "મતલબ")),
    ),
    LanguageSpec(
        key="bengali", name="Bengali", native_name="বাংলা", script="Bengali",
        script_range=(0x0980, 0x09FF), sentence_end="।",
        key_idea_heading="মূল ভাবনা {x} / {y}", learn_heading="আপনি কী শিখবেন",
        final_heading="চূড়ান্ত মূল ভাবনার সারসংক্ষেপ", polite_you="আপনি",
        script_example_right="আপনি কেমন আছেন?", script_example_wrong="Apni kemon achen?",
        avoid_use=(("প্রয়োজনীয়তা", "দরকার"), ("অর্থাৎ", "মানে")),
    ),
    LanguageSpec(
        key="odia", name="Odia", native_name="ଓଡ଼ିଆ", script="Odia",
        script_range=(0x0B00, 0x0B7F), sentence_end="।",
        key_idea_heading="ମୁଖ୍ୟ ବିଚାର {x} / {y}", learn_heading="ଆପଣ କ'ଣ ଶିଖିବେ",
        final_heading="ଅନ୍ତିମ ମୁଖ୍ୟ ବିଚାର ସାରାଂଶ", polite_you="ଆପଣ",
        script_example_right="ଆପଣ କେମିତି ଅଛନ୍ତି?", script_example_wrong="Apana kemiti achanti?",
        avoid_use=(("ଆବଶ୍ୟକତା", "ଦରକାର"), ("ଅର୍ଥାତ୍", "ମାନେ")),
    ),
    LanguageSpec(
        key="tamil", name="Tamil", native_name="தமிழ்", script="Tamil",
        script_range=(0x0B80, 0x0BFF), sentence_end=".",
        key_idea_heading="முக்கிய கருத்து {x} / {y}", learn_heading="நீங்கள் என்ன கற்றுக்கொள்வீர்கள்",
        final_heading="இறுதி முக்கியக் கருத்துச் சுருக்கம்", polite_you="நீங்கள்",
        script_example_right="நீங்கள் எப்படி இருக்கிறீர்கள்?",
        script_example_wrong="Neengal eppadi irukkireergal?",
        avoid_use=(("ஆகையால்", "அதனால்"), ("இயலாது", "முடியாது")),
    ),
    LanguageSpec(
        key="telugu", name="Telugu", native_name="తెలుగు", script="Telugu",
        script_range=(0x0C00, 0x0C7F), sentence_end=".",
        key_idea_heading="ముఖ్య ఆలోచన {x} / {y}", learn_heading="మీరు ఏమి నేర్చుకుంటారు",
        final_heading="చివరి ముఖ్య ఆలోచనల సారాంశం", polite_you="మీరు",
        script_example_right="మీరు ఎలా ఉన్నారు?", script_example_wrong="Meeru ela unnaru?",
        avoid_use=(("అవశ్యకత", "అవసరం"), ("అనగా", "అంటే")),
    ),
    LanguageSpec(
        key="kannada", name="Kannada", native_name="ಕನ್ನಡ", script="Kannada",
        script_range=(0x0C80, 0x0CFF), sentence_end=".",
        key_idea_heading="ಮುಖ್ಯ ವಿಚಾರ {x} / {y}", learn_heading="ನೀವು ಏನು ಕಲಿಯುತ್ತೀರಿ",
        final_heading="ಅಂತಿಮ ಮುಖ್ಯ ವಿಚಾರಗಳ ಸಾರಾಂಶ", polite_you="ನೀವು",
        script_example_right="ನೀವು ಹೇಗಿದ್ದೀರಿ?", script_example_wrong="Neevu hegiddeeri?",
        avoid_use=(("ಅರ್ಥಾತ್", "ಅಂದರೆ"),),
    ),
    LanguageSpec(
        key="malayalam", name="Malayalam", native_name="മലയാളം", script="Malayalam",
        script_range=(0x0D00, 0x0D7F), sentence_end=".",
        key_idea_heading="പ്രധാന ആശയം {x} / {y}", learn_heading="നിങ്ങൾ എന്ത് പഠിക്കും",
        final_heading="അന്തിമ പ്രധാന ആശയ സംഗ്രഹം", polite_you="നിങ്ങൾ",
        script_example_right="നിങ്ങൾക്ക് സുഖമാണോ?", script_example_wrong="Ningalkku sukhamaano?",
        avoid_use=(("ആവശ്യകത", "ആവശ്യം"), ("തദനന്തരം", "പിന്നെ")),
    ),
]

LANGUAGES: dict[str, LanguageSpec] = {s.key: s for s in _SPECS}


def get(key: str) -> LanguageSpec:
    return LANGUAGES[key]
