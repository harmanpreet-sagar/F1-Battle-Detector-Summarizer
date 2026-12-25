import type { Metadata } from 'next'
import localFont from 'next/font/local'
import './globals.css'

// Condensed caps for names and labels, a plain sans for prose, a mono for
// every number so gaps and lap counts line up as they tick.
//
// The files are Google Fonts' Latin subsets, kept here because fetching them
// during the build made it fail now and then.
const display = localFont({
  src: [
    { path: './fonts/barlow-condensed-600.woff2', weight: '600' },
    { path: './fonts/barlow-condensed-700.woff2', weight: '700' },
    { path: './fonts/barlow-condensed-800.woff2', weight: '800' },
  ],
  variable: '--font-display',
})
const sans = localFont({
  src: [
    { path: './fonts/barlow-400.woff2', weight: '400' },
    { path: './fonts/barlow-500.woff2', weight: '500' },
    { path: './fonts/barlow-600.woff2', weight: '600' },
  ],
  variable: '--font-sans',
})
const mono = localFont({
  src: './fonts/jetbrains-mono.woff2',
  weight: '500 700', // one variable font covers the range
  variable: '--font-mono',
})

export const metadata: Metadata = {
  title: 'F1 Battle Detector',
  description: 'Every on-track battle, detected and explained, replayed from real race data',
}

export default function RootLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return (
    <html lang="en" className={`${display.variable} ${sans.variable} ${mono.variable}`}>
      <body className="min-h-screen bg-ink-950 font-sans text-white antialiased">
        {children}
      </body>
    </html>
  )
}
