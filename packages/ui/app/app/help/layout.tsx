import { AppHeader } from '@/components/header/app-header';

export default function HelpLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col h-full">
      <AppHeader />
      <div className="flex-1 overflow-auto">{children}</div>
    </div>
  );
}
