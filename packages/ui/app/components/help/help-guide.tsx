'use client';

import { Markdown } from '@/components/ui/markdown';

interface HelpGuideProps {
  /** Guide markdown, image links already pointing at /help/images. */
  content: string;
}

/** Renders the in-app user guide as a readable, single-column page. */
export function HelpGuide({ content }: HelpGuideProps) {
  return (
    <article
      data-testid="help-guide"
      className="mx-auto max-w-[880px] px-6 py-10 text-[14px] leading-relaxed [&_h1]:mb-4 [&_h1]:text-[26px] [&_h1]:font-semibold [&_h2]:mb-3 [&_h2]:mt-10 [&_h2]:text-[20px] [&_h2]:font-semibold [&_h3]:mb-2 [&_h3]:mt-6 [&_h3]:text-[16px] [&_h3]:font-semibold [&_img]:my-4 [&_img]:w-full [&_img]:rounded-[4px] [&_img]:border [&_img]:border-subtle [&_ol]:mb-4 [&_ol]:list-decimal [&_ol]:pl-6 [&_ul]:mb-4 [&_ul]:list-disc [&_ul]:pl-6 [&_li]:mb-1 [&_table]:mb-4 [&_td]:border [&_td]:border-subtle [&_td]:px-2 [&_td]:py-1 [&_th]:border [&_th]:border-subtle [&_th]:px-2 [&_th]:py-1 [&_th]:text-left [&_blockquote]:mb-4 [&_blockquote]:border-l-2 [&_blockquote]:pl-4 [&_hr]:my-8"
    >
      <Markdown content={content} />
    </article>
  );
}
