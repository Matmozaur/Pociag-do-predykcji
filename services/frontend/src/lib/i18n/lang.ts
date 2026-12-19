// Language list and dictionaries, usable on the server and in the browser.

import { en } from './en'
import { pl, type Messages } from './pl'

export type Lang = 'pl' | 'en'
export type { Messages }

export const LANG_COOKIE = 'lang'
export const MESSAGES: Record<Lang, Messages> = { pl, en }

export function parseLang(value?: string): Lang {
    return value === 'en' ? 'en' : 'pl'
}
