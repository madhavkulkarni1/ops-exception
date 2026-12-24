import sys

with open('frontend/src/app/page.tsx', 'a', encoding='utf-8') as f:
    f.write('''
  return (
    <div className="min-h-screen bg-[#F8F9FA] text-[#1F2937] font-sans antialiased flex flex-col">
      <header className="bg-white border-b border-[#E5E7EB] sticky top-0 z-30 shadow-xs">
        <div className="max-w-7xl mx-auto px-6 h-16 flex items-center justify-between">
          <div className="flex items-center space-x-4">
            <div className="flex items-center space-x-2.5">
              <div className="h-9 w-9 rounded-xl bg-[#1A73E8] flex items-center justify-center text-white font-bold shadow-sm">
                OX
              </div>
              <div>
                <h1 className="text-sm font-semibold text-[#111827] tracking-tight">
                  OpsException Triage Console
                </h1>
                <p className="text-[11px] text-[#6B7280]">
                  Accounts Payable & Workflow Intelligence
                </p>
              </div>
            </div>
          </div>
        </div>
      </header>
      <main className="max-w-7xl mx-auto px-6 py-6 flex-1 w-full space-y-6">
        <div>Main Content Loading...</div>
      </main>
    </div>
  );
}
''')
print('Base shell appended')
