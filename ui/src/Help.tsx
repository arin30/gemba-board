/// <reference types="vite/client" />
// The Help page, drawn as a documentation site: the topic list at the side, one topic in a column of text, a
// search field, the list "On this page", and "Previous" and "Next" at the end of a topic.
// The help text itself is templates/help.html. The board sends each topic as HTML (help_routes.py, /api/help), and this
// page draws the frame around it. The address of a place is /help#<id of a topic or of a section>.
import { useEffect, useState } from "react";
import Button from "@atlaskit/button/new";
import MenuIcon from "@atlaskit/icon/core/menu";
import Textfield from "@atlaskit/textfield";
import type * as api from "./api";
import styles from "./help.css?inline";

// A link from another page names the place after "#". /help?topic=<id> opens the same place.
const placeInAddress = () => location.hash.slice(1) || new URLSearchParams(location.search).get("topic") || "";

export default function Help({ data }: { data: api.Help }) {
  const [place, setPlace] = useState(placeInAddress);
  // The help bubble of a server page opens /help?q=<question> when its script did not run.
  const [question, setQuestion] = useState(() => new URLSearchParams(location.search).get("q") ?? "");
  const [answers, setAnswers] = useState<api.HelpAnswer[]>(); // the matches of the question; undefined without a question
  const [menuOpen, setMenuOpen] = useState(false); // only a narrow page has the menu button

  const topics = data.groups.flatMap((group) => group.topics);
  const topicOf = (id: string) => topics.find((topic) => topic.id === id || topic.sections.some((section) => section.id === id));
  const topic = topicOf(place) ?? topics[0];
  const position = topics.indexOf(topic);
  const previous = topics[position - 1];
  const next = topics[position + 1];
  // During a search, the topic list shows only the topics that have a match.
  const matched = answers?.length ? answers.map((answer) => topicOf(answer.id)) : topics;

  useEffect(() => {
    // A link in the topic list or in the help text changes only the part of the address after "#".
    const followAddress = () => {
      setPlace(placeInAddress());
      setQuestion("");
      setMenuOpen(false);
    };
    addEventListener("hashchange", followAddress);
    return () => removeEventListener("hashchange", followAddress);
  }, []);

  useEffect(() => {
    // The browser looked for the place before this page drew its topic. To go to the same address again makes the
    // browser scroll to the place and mark it (":target" in help.css).
    if (place && !answers) location.replace("#" + place);
  }, [place, answers]);

  useEffect(() => {
    if (!question.trim()) return setAnswers(undefined);
    // The page asks the board a short time after the last key, and it ignores the answer to an older question.
    let current = true;
    const wait = setTimeout(async () => {
      const response = await fetch("/api/help/search?" + new URLSearchParams({ q: question })).catch(() => null);
      if (current && response?.ok) setAnswers((await response.json()).answers);
    }, 200);
    return () => {
      current = false;
      clearTimeout(wait);
    };
  }, [question]);

  // A link to the place that is open now does not change the address, so the link itself must end the search.
  const endSearch = () => setQuestion("");

  const places = (
    <ul>
      {topic.sections.map((section) => (
        <li key={section.id}><a href={`#${section.id}`}>{section.title}</a></li>
      ))}
    </ul>
  );

  return (
    <div className="help">
      <style>{styles}</style>
      <div className="help-columns">
        <div className="help-side">
          <div className="help-bar">
            <span className="help-menu">
              <Button iconBefore={MenuIcon} aria-expanded={menuOpen} onClick={() => setMenuOpen(!menuOpen)}>Topics</Button>
            </span>
            <Textfield
              type="search"
              aria-label="Search Help"
              placeholder="Search Help"
              maxLength={160}
              value={question}
              onChange={(event) => setQuestion(event.currentTarget.value)}
            />
          </div>
          <nav className={menuOpen ? "help-topics open" : "help-topics"} aria-label="Help topics">
            {data.groups
              .filter((group) => group.topics.some((each) => matched.includes(each)))
              .map((group) => (
                <div key={group.title}>
                  <h2>{group.title}</h2>
                  <ul>
                    {group.topics
                      .filter((each) => matched.includes(each))
                      .map((each) => (
                        <li key={each.id}>
                          <a href={`#${each.id}`} aria-current={each === topic && !answers ? "page" : undefined} onClick={endSearch}>
                            {each.title}
                          </a>
                        </li>
                      ))}
                  </ul>
                </div>
              ))}
          </nav>
        </div>

        {answers ? (
          <div className="help-main" aria-live="polite">
            <div className="help-article help-text">
              <h2>Matches for “{question.trim()}”</h2>
              {answers.length === 0 && <p>No section matches those words. Try other words, or pick a topic in the list.</p>}
              <ol className="help-matches">
                {answers.map((answer) => (
                  <li key={answer.id}>
                    <a href={`#${answer.id}`} onClick={endSearch}>{answer.title}</a>
                    <p>{answer.summary}</p>
                    <small>{topicOf(answer.id)?.title}</small>
                  </li>
                ))}
              </ol>
            </div>
          </div>
        ) : (
          <div className="help-main">
            <article className="help-article">
              {topic.sections.length > 3 && (
                <details className="help-places">
                  <summary>On this page</summary>
                  {places}
                </details>
              )}
              {/* The text is the board's own file templates/help.html. It holds no data of a user. */}
              <div className="help-text" dangerouslySetInnerHTML={{ __html: topic.html }} />
              {position === 0 && (
                <ul className="help-cards">
                  {data.groups.flatMap((group) =>
                    group.topics.filter((each) => each !== topic).map((each) => (
                      <li key={each.id}>
                        <a href={`#${each.id}`}><small>{group.title}</small>{each.title}</a>
                      </li>
                    )),
                  )}
                </ul>
              )}
              <nav className="help-turn" aria-label="Previous and next topic">
                {previous && <a href={`#${previous.id}`} rel="prev"><small>Previous</small>{previous.title}</a>}
                {next && <a href={`#${next.id}`} rel="next"><small>Next</small>{next.title}</a>}
              </nav>
            </article>
            {topic.sections.length > 3 && (
              <aside className="help-places" aria-label="On this page">
                <h2>On this page</h2>
                {places}
              </aside>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
