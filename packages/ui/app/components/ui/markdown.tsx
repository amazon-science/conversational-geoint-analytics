'use client';

import React, {
  useState,
  useMemo,
  CSSProperties,
  ReactNode,
} from 'react';
import { CheckCircle2, Clipboard } from 'lucide-react';
import './markdown.module.css';
import ReactMarkdown, { Components } from 'react-markdown';
import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter';
import {
  vscDarkPlus,
  oneLight,
} from 'react-syntax-highlighter/dist/cjs/styles/prism';
import { useTheme } from 'next-themes';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';

interface MarkdownProps {
  content: string;
  isStreaming?: boolean;
}

const arePropsEqual = (prevProps: MarkdownProps, nextProps: MarkdownProps) => {
  if (
    prevProps.content === nextProps.content &&
    prevProps.isStreaming === nextProps.isStreaming
  )
    return true;

  if (nextProps.isStreaming) {
    if (nextProps.content.startsWith(prevProps.content)) {
      const newChars = nextProps.content.length - prevProps.content.length;

      // Only apply minimal optimization during streaming:
      // Re-render at least every ~20 characters
      if (newChars > 0 && newChars % 20 === 0) return false;

      // Re-render on important semantic breaks regardless of character count
      const lastChar = nextProps.content[nextProps.content.length - 1];
      const lastFewChars = nextProps.content.slice(-5);

      const isSemanticBreak =
        ['.', '!', '?'].includes(lastChar) || // End of sentence
        lastChar === '\n' || // New line
        /\n\s*\n$/.test(lastFewChars) || // Paragraph break
        /`{3}/.test(lastFewChars); // Code block boundary

      if (isSemanticBreak) return false;
    }
  }

  // For non-streaming content or any other case, default to rendering
  // This ensures changes are always reflected
  return false;
};

// Pre-create static props to avoid recreation on each render
const lineNumberStyleBase: CSSProperties = {
  color: 'var(--tw-prose-bullets, rgb(106, 153, 85))',
  userSelect: 'none' as const,
  paddingRight: '1em',
};

const customStyleBase: CSSProperties = {
  backgroundColor: 'transparent',
  margin: 0,
  padding: '0.6666667em 1em',
  background: 'transparent',
};

const codeTagPropsBase = {
  className: 'bg-transparent font-inherit text-shadow-none text-foreground',
};

// Create memoized theme styles - this way they're only computed once per theme change
const useSyntaxStyles = () => {
  const { theme } = useTheme();

  return useMemo(() => {
    return theme === 'dark' ? vscDarkPlus : oneLight;
  }, [theme]);
};

const CodeBlock = React.memo(
  ({
    language,
    children,
    className,
    ...props
  }: {
    language: string;
    children: React.ReactNode;
    className?: string;
    [key: string]: any;
  }) => {
    const [copied, setCopied] = useState(false);
    const syntaxStyle = useSyntaxStyles();

    const codeString = React.useMemo(() => {
      if (typeof children === 'string') return children;
      if (Array.isArray(children)) return children.join('');
      return String(children || '');
    }, [children]);

    const copyToClipboard = React.useCallback(async () => {
      try {
        await navigator.clipboard.writeText(codeString);
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
      } catch (err) {
        console.error('Failed to copy code', err);
      }
    }, [codeString]);

    // Pre-memoize UI elements to prevent recreation
    const copyButton = React.useMemo(
      () => (
        <button
          onClick={copyToClipboard}
          className="p-0 px-1 rounded text-secondary-foreground flex items-center gap-1 text-xs border-none cursor-pointer"
          aria-label="Copy code"
        >
          {copied ? (
            <CheckCircle2 className="icon-xxs" />
          ) : (
            <Clipboard className="icon-xxs" />
          )}
          <span>{copied ? 'Copied!' : 'Copy'}</span>
        </button>
      ),
      [copied, copyToClipboard],
    );

    const headerSection = React.useMemo(
      () => (
        <div className="flex justify-between items-center py-3 px-4 bg-surface-tertiary text-prose text-xs">
          <div className="font-mono text-xs text-secondary-foreground opacity-80">
            {language || 'text'}
          </div>
          <div className="flex gap-2">{copyButton}</div>
        </div>
      ),
      [language, copyButton],
    );

    const highlighter = React.useMemo(
      () => (
        <SyntaxHighlighter
          style={syntaxStyle}
          language={language || 'text'}
          PreTag="div"
          showLineNumbers={false}
          lineNumberStyle={lineNumberStyleBase}
          wrapLines={true}
          customStyle={customStyleBase}
          codeTagProps={codeTagPropsBase}
          className={`${className || ''}`}
          {...props}
        >
          {codeString}
        </SyntaxHighlighter>
      ),
      [syntaxStyle, language, codeString, className, props],
    );

    return (
      <div className="relative mb-4 font-mono rounded-xl overflow-hidden border border-subtle">
        {headerSection}

        <div className="relative rounded-b-xl bg-card dark:bg-background border-t border-subtle p-2">
          {highlighter}
        </div>
      </div>
    );
  },
  (prevProps, nextProps) => {
    return (
      prevProps.language === nextProps.language &&
      prevProps.className === nextProps.className &&
      String(prevProps.children) === String(nextProps.children)
    );
  },
);

CodeBlock.displayName = 'CodeBlock';

// Pre-create remarkPlugins array to prevent recreating on each render
const remarkPluginsArray = [remarkGfm, remarkMath];
const rehypePluginsArray = [rehypeKatex];

export const Markdown = React.memo(({ content }: MarkdownProps) => {
  const markdownComponents = useMemo(
    () =>
      ({
        // Use type assertion to satisfy ReactMarkdown's Components interface
        code({
          inline,
          className,
          children,
          ...props
        }: {
          inline?: boolean;
          className?: string;
          children: ReactNode;
          [key: string]: any;
        }) {
          const match = /language-(\w+)/.exec(className || '');

          const codeString =
            typeof children === 'string'
              ? children
              : Array.isArray(children)
                ? children.join('')
                : String(children || '');

          const hasNewlines = inline && codeString.includes('\n');

          // Even if ReactMarkdown thinks it's not inline, we check if it really looks like
          // an inline reference (short, single line text that might be misclassified)
          const trimmedCode = codeString.trim();
          const isActuallyInlineReference =
            !inline &&
            !trimmedCode.includes('\n') &&
            !trimmedCode.startsWith('```') &&
            !match; // No language specified

          if (!inline && !isActuallyInlineReference) {
            // This is a genuine code block, not an inline reference
            return (
              <CodeBlock
                language={match ? match[1] : 'text'}
                className={className}
                {...props}
              >
                {children}
              </CodeBlock>
            );
          } else {
            // Apply special class for inline code with newlines
            return (
              <code
                className={`${className || ''} ${hasNewlines ? 'block whitespace-pre overflow-x-auto p-2 font-mono bg-surface-tertiary border border-subtle rounded-md' : 'py-0.5 px-1.5 mx-0.5 text-primary-text text-[0.7rem] bg-surface-tertiary rounded border-[0.5px] border-subtle'}`}
                {...props}
              >
                {children}
              </code>
            );
          }
        },
        p({ children }: { children: ReactNode }) {
          return <div className="mb-4 last:mb-0">{children}</div>;
        },
        ul({ children }: { children: ReactNode }) {
          return <ul className="list-disc pl-6 mb-4">{children}</ul>;
        },
        ol({ children }: { children: ReactNode }) {
          return <ol className="list-decimal pl-6 mb-4">{children}</ol>;
        },
        li({ children }: { children: ReactNode }) {
          return <li className="mb-1">{children}</li>;
        },
        h1({ children }: { children: ReactNode }) {
          return (
            <h1 className="text-2xl font-bold mb-4 mt-6 text-content-primary">
              {children}
            </h1>
          );
        },
        h2({ children }: { children: ReactNode }) {
          return (
            <h2 className="text-xl font-bold mb-3 mt-5 text-content-primary">
              {children}
            </h2>
          );
        },
        h3({ children }: { children: ReactNode }) {
          return (
            <h3 className="text-lg font-bold mb-2 mt-4 text-content-primary">
              {children}
            </h3>
          );
        },
        blockquote({ children }: { children: ReactNode }) {
          return (
            <blockquote className="border-l-4 border-muted pl-4 italic my-4">
              {children}
            </blockquote>
          );
        },
        table({ children }: { children: ReactNode }) {
          return (
            <div className="overflow-x-auto mb-4">
              <table className="min-w-full divide-y divide-border">
                {children}
              </table>
            </div>
          );
        },
        thead({ children }: { children: ReactNode }) {
          return <thead className="bg-muted">{children}</thead>;
        },
        tbody({ children }: { children: ReactNode }) {
          return (
            <tbody className="divide-y divide-border/50">{children}</tbody>
          );
        },
        tr({ children }: { children: ReactNode }) {
          return <tr>{children}</tr>;
        },
        th({ children }: { children: ReactNode }) {
          return (
            <th className="px-3 py-2 text-left text-sm font-semibold">
              {children}
            </th>
          );
        },
        td({ children }: { children: ReactNode }) {
          return <td className="px-3 py-2 text-sm">{children}</td>;
        },
        a({
          href,
          children,
          ...props
        }: {
          href?: string;
          children: ReactNode;
          [key: string]: any;
        }) {
          return (
            <a href={href} target="_blank" rel="noopener noreferrer" {...props}>
              {children}
            </a>
          );
        },
      }) as Components,
    [],
  ); // Empty dependency array because these components never need to change

  return (
    <ReactMarkdown
      unwrapDisallowed={true}
      remarkPlugins={remarkPluginsArray}
      rehypePlugins={rehypePluginsArray}
      components={markdownComponents}
    >
      {content}
    </ReactMarkdown>
  );
}, arePropsEqual);

Markdown.displayName = 'Markdown';
