"""Answers a question from the Help page itself (U-93). There is no language model: each Help section is
scored by the words of the question that appear in it, a word in its title counting three times."""
import html
import re
from pathlib import Path

HELP = Path(__file__).with_name("templates") / "help.html"
# Words that say nothing about which form a question is about.
COMMON = {"a", "an", "and", "are", "at", "be", "by", "can", "do", "does", "for", "from", "how", "i", "in", "is", "it",
          "me", "my", "of", "on", "or", "the", "this", "that", "to", "what", "when", "where", "which", "who", "why",
          "with", "you", "your"}


def _stem(word):
    """A crude stem, so that replies, reply and posted, post match."""
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    for ending in ("ing", "ed", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 3 and not word.endswith("ss"):
            return word[:-len(ending)]
    return word


def _words(text):
    # "to-do" stays one word, and "todo" is read as the same word.
    found = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", text.lower().replace("todo", "to-do"))
    return {_stem(word) for word in found if word not in COMMON}


def _plain(fragment):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment))).strip()


def _topics():
    """Each topic of Help, in the order of the file: the text from one <h2 id> to the next."""
    topics = []
    for part in re.split(r'(?=<h2 id=")', HELP.read_text())[1:]:
        topic_id, title = re.match(r'<h2 id="(help-[a-z-]+)">(.*?)</h2>', part).groups()
        # A place in a topic is a form section or a heading with an id. A link can open a place, and "On this page"
        # lists the places. Its title is the <h3> that follows the id.
        places = re.findall(r'id="(help-[a-z0-9-]+)"[^>]*>\s*(?:<h3>)?(.*?)</h3>', part.split("</h2>", 1)[1])
        topics.append({"id": topic_id, "title": _plain(title), "html": part,
                       "sections": [{"id": place, "title": _plain(heading)} for place, heading in places]})
    return topics


# The topic list of the Help page, for a reader who manages the factory: each group and the topics in it.
# A topic that no group names goes to "Reference", so a new topic in help.html shows without a change here.
GROUPS = {
    "Start here": ["help-start", "help-overview"],
    "Your daily pages": ["help-group-everywhere", "help-group-work"],
    "Settings": ["help-group-operations"],
}


def _contents():
    topics = _topics()
    named = {topic_id for ids in GROUPS.values() for topic_id in ids}
    groups = [{"title": title, "topics": [topic for topic in topics if topic["id"] in ids]} for title, ids in GROUPS.items()]
    return groups + [{"title": "Reference", "topics": [topic for topic in topics if topic["id"] not in named]}]


CONTENTS = _contents()


def _sections():
    """Each form section, with the words that a question can match."""
    sections = []
    for section_id, body in re.findall(r'<section id="(help-[a-z0-9-]+)"[^>]*>(.*?)</section>', HELP.read_text(), re.S):
        title = _plain(re.search(r"<h3>(.*?)</h3>", body, re.S).group(1))
        first = re.search(r"<p>(.*?)</p>", body, re.S)
        sections.append({"id": section_id, "title": title, "summary": _plain(first.group(1)) if first else "",
                         "title_words": _words(title), "words": _words(_plain(body))})
    return sections


SECTIONS = _sections()


def best_sections(question, limit=3):
    """The Help sections that best match the question, best first; none when no word of it matches."""
    asked = _words(question)
    scored = []
    for position, section in enumerate(SECTIONS):
        score = sum(3 if word in section["title_words"] else 1 if word in section["words"] else 0 for word in asked)
        if score:
            scored.append((-score, position, section))
    return [section for _, _, section in sorted(scored)[:limit]]
