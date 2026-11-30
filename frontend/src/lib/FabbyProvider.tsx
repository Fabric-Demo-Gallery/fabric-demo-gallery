"use client";

import {
  createContext, useContext, useEffect, useRef, useState,
  type FormEvent, type ReactNode,
} from "react";
import { Button, Spinner } from "@fluentui/react-components";
import {
  AppsRegular, ArrowExpandRegular, ArrowCollapseAllRegular, ArrowCounterclockwiseRegular,
  ArrowRightRegular, ArrowUpRegular, CheckmarkRegular, CopyRegular, DismissRegular,
  ErrorCircleRegular, OpenRegular, PlayRegular, ShieldCheckmarkRegular,
  SquareRegular, WrenchRegular,
} from "@fluentui/react-icons";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useAuth } from "./AuthProvider";
import { chatWithFabby } from "./api";
import { explainError } from "./errorHelp";
import { FabbyLogo } from "./FabbyLogo";
import styles from "./FabbyChat.module.css";
import {
  FABBY_ISSUES_URL, FABBY_MESSAGE_LIMIT, buildFabbyHistory, fabbyAnswerBlocks,
  fabbyErrorDraft, fabbyPageLabel, safeFabbyLink, sanitizeFabbyText,
  type FabbyMessage, type FabbySource,
} from "./fabby";

interface DraftRequest {
  owner: string;
  text: string;
}

const FabbyContext = createContext<((text: string) => void) | null>(null);

export function FabbyProvider({ children }: { children: ReactNode }) {
  const { account, initialized } = useAuth();
  const owner = initialized && account ? `${account.homeAccountId}:${account.tenantId}` : null;
  const [draft, setDraft] = useState<DraftRequest | null>(null);

  useEffect(() => { setDraft(null); }, [owner]);

  return (
    <FabbyContext.Provider value={owner ? (text) => setDraft({ owner, text }) : null}>
      {children}
      {owner && <FabbyChat key={owner} draftRequest={draft?.owner === owner ? draft : null} />}
    </FabbyContext.Provider>
  );
}

export function AskFabbyButton({ error }: { error: string }) {
  const prepareDraft = useContext(FabbyContext);
  if (!prepareDraft) return null;
  return (
    <Button
      appearance="subtle"
      size="small"
      icon={{ children: <FabbyLogo size={24} />, style: { width: 24, height: 24 } }}
      onClick={() => prepareDraft(fabbyErrorDraft(error, explainError(error).guidance))}
    >
      Ask Fabby about this error
    </Button>
  );
}

type ChatEntry = FabbyMessage & { sources?: FabbySource[] };

function FabbyLink({ href, text, className }: { href: string; text: string; className: string }) {
  return href === FABBY_ISSUES_URL ? (
    <a href={href} target="_blank" rel="noopener noreferrer" className={className}
      aria-label={`${text} (opens in a new tab)`}>
      {text} <OpenRegular aria-hidden />
    </a>
  ) : <Link href={href} className={className}>{text}<ArrowRightRegular aria-hidden /></Link>;
}

function InlineAnswer({ text }: { text: string }) {
  return text.split(/(\[[^\]\n]+\]\([^)]+\)|\*\*[^*\n]+\*\*|`[^`\n]+`)/g).map((part, index) => {
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={index}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`") && part.endsWith("`")) return <code key={index}>{part.slice(1, -1)}</code>;
    const match = part.match(/^\[([^\]\n]+)\]\(([^)]+)\)$/);
    const href = match && safeFabbyLink(match[2]);
    return href && match
      ? <FabbyLink key={index} href={href} text={match[1]} className={styles.link} />
      : <span key={index}>{part}</span>;
  });
}

function AnswerText({ text }: { text: string }) {
  return fabbyAnswerBlocks(text).map((block, index) => {
    if (block.type === "paragraph") return <p key={index}><InlineAnswer text={block.lines.join("\n")} /></p>;
    const List = block.type === "numbered" ? "ol" : "ul";
    return <List key={index}>{block.lines.map((line, item) => <li key={item}><InlineAnswer text={line} /></li>)}</List>;
  });
}

const starters = [
  { title: "Find my next demo", detail: "Discover the right industry and scenario", prompt: "Help me choose a demo for my industry and goals.", Icon: AppsRegular },
  { title: "Guide my first deployment", detail: "From prerequisites to a ready-to-use workspace", prompt: "Guide me through my first deployment, starting with the prerequisites.", Icon: PlayRegular },
  { title: "Help me fix an error", detail: "Understand what happened and what to try", prompt: "Help me troubleshoot a gallery error. What details should I check and share safely?", Icon: WrenchRegular },
];

function FabbyChat({ draftRequest }: { draftRequest: DraftRequest | null }) {
  const { getFabricToken } = useAuth();
  const pathname = usePathname();
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState<number | null>(null);
  const [draft, setDraft] = useState("");
  const [messages, setMessages] = useState<ChatEntry[]>([]);
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState("");
  const controllerRef = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const launcherRef = useRef<HTMLButtonElement>(null);
  const historyRef = useRef<HTMLDivElement>(null);
  const previousOpen = useRef(false);
  const copyTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const copyVersion = useRef(0);
  const busy = pending !== null;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      controllerRef.current?.abort();
      if (copyTimer.current) clearTimeout(copyTimer.current);
    };
  }, []);

  useEffect(() => {
    if (!draftRequest) return;
    setDraft(draftRequest.text);
    setOpen(true);
    setError("");
    inputRef.current?.focus();
  }, [draftRequest]);

  useEffect(() => {
    if (open) inputRef.current?.focus();
    else if (previousOpen.current) launcherRef.current?.focus();
    previousOpen.current = open;
  }, [open]);

  useEffect(() => {
    if (open && historyRef.current) {
      historyRef.current.scrollTop = messages.length || pending ? historyRef.current.scrollHeight : 0;
    }
  }, [messages, pending, open]);

  useEffect(() => {
    if (!open || !inputRef.current) return;
    inputRef.current.style.height = "auto";
    inputRef.current.style.height = `${Math.min(inputRef.current.scrollHeight, 120)}px`;
  }, [draft, open, expanded]);

  function newChat() {
    copyVersion.current += 1;
    setMessages([]);
    setDraft("");
    setError("");
    setCopied(null);
    inputRef.current?.focus();
  }

  async function copyReply(content: string, index: number) {
    const version = ++copyVersion.current;
    try {
      await navigator.clipboard.writeText(content);
      if (!mounted.current || version !== copyVersion.current) return;
      setCopied(index);
      if (copyTimer.current) clearTimeout(copyTimer.current);
      copyTimer.current = setTimeout(() => setCopied(null), 2000);
    } catch {
      if (mounted.current && version === copyVersion.current) {
        setError("Couldn't copy the reply. You can select its text and copy it manually.");
      }
    }
  }

  function close() {
    setOpen(false);
    launcherRef.current?.focus();
  }

  function stopReply(message = "Reply stopped. Your draft is ready to retry.") {
    controllerRef.current?.abort();
    controllerRef.current = null;
    setPending(null);
    setError(message);
    inputRef.current?.focus();
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    if (controllerRef.current || !draft.trim() || draft.length > FABBY_MESSAGE_LIMIT) return;
    const content = sanitizeFabbyText(draft.trim());
    const controller = new AbortController();
    controllerRef.current = controller;
    setPending(content);
    setError("");
    const timeout = setTimeout(() => {
      if (mounted.current && controllerRef.current === controller) {
        stopReply("Fabby took too long to respond. Your draft is ready to retry.");
      }
    }, 45000);
    try {
      const history = buildFabbyHistory(messages, content, pathname);
      const token = await getFabricToken({ allowRedirect: false });
      if (controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
      const result = await chatWithFabby(token, history, pathname, controller.signal);
      if (!mounted.current || controllerRef.current !== controller) return;
      setMessages((previous) => [
        ...previous.slice(-58),
        { role: "user", content },
        { role: "assistant", content: result.reply, sources: result.sources },
      ]);
      // An error-help button may have prepared a new draft while this reply ran.
      setDraft((current) => current.trim() === draft.trim() ? "" : current);
    } catch (cause) {
      if (!mounted.current || controllerRef.current !== controller) return;
      setError(cause instanceof Error
        ? sanitizeFabbyText(cause.message).slice(0, FABBY_MESSAGE_LIMIT)
        : "Couldn't reach Fabby. Please try again.");
    } finally {
      clearTimeout(timeout);
      if (mounted.current && controllerRef.current === controller) {
        setPending(null);
        controllerRef.current = null;
        inputRef.current?.focus();
      }
    }
  }

  return (
    <>
      {open && (
        <section
          id="fabby-chat"
          role="dialog"
          aria-modal="false"
          aria-labelledby="fabby-title"
          className={`${styles.panel} ${expanded ? styles.expanded : ""}`}
          onKeyDown={(event) => {
            if (event.key === "Escape") { event.stopPropagation(); close(); }
          }}
        >
          <header className={styles.header}>
            <FabbyLogo size={40} />
            <div className={styles.identity}>
              <h2 id="fabby-title" className={styles.title}>Fabby</h2>
              <p className={styles.subtitle}>Your Fabric gallery companion</p>
            </div>
            <div className={styles.headerActions}>
              <button type="button" className={styles.iconButton} title="Start a new chat" aria-label="Start a new chat"
                disabled={busy || (!messages.length && !draft && !error)} onClick={newChat}>
                <ArrowCounterclockwiseRegular aria-hidden />
              </button>
              <button type="button" className={`${styles.iconButton} ${styles.expandButton}`}
                title={expanded ? "Compact chat" : "Expand chat"} aria-label={expanded ? "Compact chat" : "Expand chat"}
                aria-pressed={expanded} onClick={() => setExpanded(!expanded)}>
                {expanded ? <ArrowCollapseAllRegular aria-hidden /> : <ArrowExpandRegular aria-hidden />}
              </button>
              <button type="button" className={styles.iconButton} title="Close Fabby" aria-label="Close Fabby" onClick={close}>
                <DismissRegular aria-hidden />
              </button>
            </div>
          </header>
          <div className={styles.context} title="Only this page's path is shared, not your deployment data.">
            <AppsRegular aria-hidden /><span>Page context</span><span aria-hidden>/</span>
            <strong>{fabbyPageLabel(pathname)}</strong>
          </div>
          <div ref={historyRef} className={styles.history}>
            {!messages.length && !busy && (
              <div className={styles.welcome}>
                <p className={styles.eyebrow}>A LITTLE HELP FROM FABBY</p>
                <h3 className={styles.welcomeTitle}>Less guesswork.<br />More great demos.</h3>
                <p className={styles.welcomeDescription}>
                  Let&apos;s find your next demo, get it running,<br />or work through a bump along the way.
                </p>
                <div className={styles.suggestions} aria-label="Suggested questions">
                  {starters.map(({ title, detail, prompt, Icon }) => (
                    <button key={title} type="button" className={styles.suggestion}
                      onClick={() => { setDraft(prompt); setError(""); inputRef.current?.focus(); }}>
                      <span className={styles.suggestionIcon}><Icon aria-hidden /></span>
                      <span className={styles.suggestionText}><strong>{title}</strong><span>{detail}</span></span>
                      <ArrowRightRegular aria-hidden className={styles.suggestionArrow} />
                    </button>
                  ))}
                </div>
                <p className={styles.welcomeHint}><ShieldCheckmarkRegular aria-hidden />I guide. You stay in control of your resources.</p>
              </div>
            )}
            <div role="log" aria-live="polite" aria-relevant="additions" aria-label="Conversation with Fabby">
              {messages.map((message, index) => (
                <div key={index} className={`${styles.message} ${message.role === "user" ? styles.user : ""}`}>
                  <div className={styles.speaker}>
                    {message.role === "assistant" && <FabbyLogo size={24} />}
                    <span>{message.role === "user" ? "You" : "Fabby"}</span>
                    {message.role === "assistant" && <small>Gallery guide</small>}
                  </div>
                  {message.role === "assistant"
                    ? <div className={styles.answer}><AnswerText text={message.content} /></div>
                    : <div className={styles.userBubble}>{message.content}</div>}
                  {message.sources?.some((source) => safeFabbyLink(source.url)) && (
                    <>
                      <p className={styles.sourceLabel}>Explore next</p>
                      <nav aria-label="Related pages" className={styles.sources}>
                        {message.sources.map((source, sourceIndex) => {
                          const href = safeFabbyLink(source.url);
                          return href ? <FabbyLink key={sourceIndex} href={href} text={source.title} className={styles.source} /> : null;
                        })}
                      </nav>
                    </>
                  )}
                  {message.role === "assistant" && (
                    <button type="button" className={styles.copy} onClick={() => void copyReply(message.content, index)}
                      aria-label={copied === index ? "Reply copied" : "Copy Fabby's reply"}>
                      {copied === index ? <CheckmarkRegular aria-hidden /> : <CopyRegular aria-hidden />}
                      <span aria-live="polite">{copied === index ? "Copied" : "Copy reply"}</span>
                    </button>
                  )}
                </div>
              ))}
            </div>
            {pending && (
              <div className={`${styles.message} ${styles.user}`}>
                <span className={styles.speaker}>You</span><div className={styles.userBubble}>{pending}</div>
              </div>
            )}
            {busy && <div className={styles.thinking}><FabbyLogo size={24} /><Spinner size="tiny" label="Fabby is thinking..." /></div>}
          </div>
          <form className={styles.composer} onSubmit={send}>
            {error && <div role="alert" className={styles.error}><ErrorCircleRegular aria-hidden /><span>{error}</span></div>}
            <div className={styles.inputSurface}>
              <label htmlFor="fabby-message" className={styles.visuallyHidden}>Message Fabby</label>
              <textarea
                id="fabby-message" ref={inputRef} className={styles.input} rows={2}
                value={draft} maxLength={FABBY_MESSAGE_LIMIT} readOnly={busy}
                placeholder="Ask a question, or paste a redacted error..."
                aria-describedby="fabby-privacy-summary"
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    event.currentTarget.form?.requestSubmit();
                  }
                }}
              />
              <div className={styles.toolbar}>
                <span className={styles.keyboardHint}>Enter to send · Shift+Enter for a new line</span>
                {!!draft.length && (
                  <span className={`${styles.count} ${draft.length > 3600 ? styles.countWarning : ""}`} aria-label={`${draft.length} of ${FABBY_MESSAGE_LIMIT} characters`}>
                    {draft.length}/{FABBY_MESSAGE_LIMIT}
                  </span>
                )}
                {busy
                  ? <button key="stop" type="button" className={`${styles.send} ${styles.stop}`}
                      onClick={(event) => { event.preventDefault(); stopReply(); }}><SquareRegular aria-hidden />Stop reply</button>
                  : <button key="send" type="submit" className={styles.send} aria-label="Send" title="Send message" disabled={!draft.trim()}>
                      <ArrowUpRegular aria-hidden />
                    </button>}
              </div>
            </div>
            <p id="fabby-privacy-summary" className={styles.privacySummary}>
              Chat &amp; page context are sent to Azure AI. Don&apos;t share secrets.<br />
              AI can make mistakes. Verify before acting.
            </p>
          </form>
          <footer className={styles.footer}>
            <FabbyLink href={FABBY_ISSUES_URL} text="GitHub Issues" className={styles.footerLink} />
            <details className={styles.privacy}>
              <summary>Privacy &amp; data</summary>
              <div className={styles.privacyContent}>
                <strong>Your conversation, your control.</strong>
                <p>Messages, recent chat and the current page path go to the gallery&apos;s Azure AI service.
                  Fabby cannot inspect your tenant or change your resources.</p>
                <p>Review error drafts before sending. Never include secrets or personal data.
                  GitHub Issues is public; remove sensitive details before posting.</p>
                <p>Chat stays in browser memory. Start a new chat, refresh or sign out to discard it.
                  The gallery does not store chat transcripts.</p>
              </div>
            </details>
          </footer>
        </section>
      )}
      <button ref={launcherRef} type="button" className={`${styles.launcher} ${open ? styles.launcherOpen : ""}`}
        aria-label={open ? "Hide Fabby" : "Ask Fabby"}
        aria-expanded={open} aria-controls={open ? "fabby-chat" : undefined} aria-haspopup="dialog"
        onClick={() => open ? close() : setOpen(true)}>
        <FabbyLogo size={36} />
        <span className={styles.launcherText}><strong>{open ? "Hide Fabby" : "Ask Fabby"}</strong><span>Your demo companion</span></span>
        {open ? <DismissRegular className={styles.launcherArrow} aria-hidden /> : <ArrowUpRegular className={styles.launcherArrow} aria-hidden />}
      </button>
    </>
  );
}
