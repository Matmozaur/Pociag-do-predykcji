import type { Metadata, Viewport } from 'next'
import { cookies } from 'next/headers'
import { I18nProvider } from '@/lib/i18n/I18nProvider'
import { LANG_COOKIE, MESSAGES, parseLang } from '@/lib/i18n/lang'
import '@/styles/globals.css'
import { Providers } from './providers'

async function requestLang() {
    return parseLang((await cookies()).get(LANG_COOKIE)?.value)
}

export async function generateMetadata(): Promise<Metadata> {
    const { title, description } = MESSAGES[await requestLang()].app
    return { title, description }
}

// viewport-fit=cover lets the shell pad around notches and the home indicator (env(safe-area-inset-*)).
export const viewport: Viewport = {
    width: 'device-width',
    initialScale: 1,
    viewportFit: 'cover',
    themeColor: '#1a1d27',
    colorScheme: 'dark',
}

export default async function RootLayout({ children }: { children: React.ReactNode }) {
    const lang = await requestLang()
    return (
        <html lang={lang} className="dark">
            <body>
                <I18nProvider lang={lang}>
                    <Providers>{children}</Providers>
                </I18nProvider>
            </body>
        </html>
    )
}
