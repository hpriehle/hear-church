// The copy of each /languages/<name> page (pages/languages/[lang].astro) and its line on /languages.
// Every product fact here comes from the app or the live site. Change them together:
//   voices: download/src/credits.html · Bible wording: app/scripture.py DEFAULT_BIBLES, as on /setup
//   wording style (Latin American Spanish, Brazilian Portuguese, Simplified Chinese): app/translate/prompts.py
//   who can speak: SPEAKER_LIST in languages.js · Wolof on Intel Macs: mac/HearChurch/Sources/Profile.swift
// sample: the voice credit, only where components/Demo.astro has a recording for that language.
import { LANGUAGES, SPEAKER_LIST } from "./languages.js";

const COPY = {
  fr: {
    title: "French Church Translation, Live on Every Phone | Hear Church",
    description: "Live French translation for church services. French-speaking members read captions and hear a French voice on their own phones, seconds behind the speaker.",
    h1: "Live French translation for your church service",
    short: "Captions and two voices. The speaker can talk in French too.",
    sample: "French voice: SIWIS (CC BY 4.0)",
    lede: "When members of your congregation speak French, Hear Church gives them the whole service in French as it happens, on their own phones.",
    who: "French is the church language of many families from West and Central Africa, Haiti, France, Belgium, Switzerland and Quebec. In an English-speaking congregation they often catch the greeting and lose the sermon. Some manage everyday English well and still lose the thread when a preacher speaks fast or reads from scripture. For many African members French is a second language, learned at school, and it is still the one they read the Bible in.",
    hears: "A French listener scans your QR code, picks Français and puts in headphones. French captions appear on the phone and a French voice reads them, a few seconds behind the speaker. Hear Church has two French voices, a man's and a woman's. When an English speaker names a verse, like “John 3:16”, Hear Church uses the published wording of the Louis Segond 1910 Bible, the one many French-speaking Protestants grew up with.",
    speaker: "Yes. A guest preacher from a French-speaking church, or a member giving a testimony, can speak in French. The person at the computer switches the speaker's language to French. Hear Church then adds an English translation, and French-speaking members are told to listen in the room.",
  },
  wo: {
    title: "Wolof Church Translation for Senegalese Members | Hear Church",
    description: "Live Wolof translation for church services. Wolof-speaking members read captions and hear a Wolof voice on their own phones while the sermon is preached.",
    h1: "Live Wolof translation for your church service",
    short: "Captions and two voices, for listening.",
    lede: "Hear Church translates your service into Wolof as it is spoken, so Wolof-speaking members can follow on their own phones.",
    who: "Wolof is the most widely spoken language of Senegal, and it is also spoken in The Gambia and Mauritania. Many Senegalese members learned French at school, but Wolof is what they speak at home and with each other. A sermon in English reaches them through two layers: English into the French they studied, then into the language they think in. Hearing it in Wolof removes both.",
    hears: "A Wolof listener scans your QR code, picks Wolof and puts in headphones. Wolof captions appear on the phone and a Wolof voice reads them, a few seconds behind the speaker. There are two Wolof voices, a man's and a woman's. Bible verses are translated like the rest of the sermon. A member who reads French more easily than Wolof can pick French instead, because each listener chooses on their own phone. Wolof isn't available on an Intel Mac, so use a Mac with Apple silicon for it.",
    speaker: `No. Today Wolof is for listening. Hear Church can't follow a speaker who talks in Wolof, so a Wolof sermon isn't translated for the rest of the congregation. The speaker can talk in ${SPEAKER_LIST}.`,
  },
  es: {
    title: "Spanish Church Translation, Live in Your Service | Hear Church",
    description: "Live Spanish translation for church services. Spanish-speaking members read captions and hear a Spanish voice on their own phones, seconds behind the speaker.",
    h1: "Live Spanish translation for your church service",
    short: "Latin American Spanish, with captions and two voices. The speaker can talk in Spanish too.",
    sample: "Spanish voice: Ald (public domain)",
    lede: "Hear Church translates your service into Spanish as it is spoken. Spanish-speaking members follow every sentence on their own phones.",
    who: "Spanish-speaking members come from Mexico, Central America, the Caribbean, South America and Spain, and they don't all use the same words. Often the children are fluent in English and the parents and grandparents are not, so a family sits together and only half of it follows the sermon. Some churches hold a separate Spanish service. Translation lets a family that wants to stay in one room do that.",
    hears: "A Spanish listener scans your QR code, picks Español and puts in headphones. Spanish captions appear on the phone and a Spanish voice reads them, a few seconds behind the speaker. Hear Church writes clear, neutral Latin American Spanish that speakers from any country understand easily, and it speaks to the congregation as “ustedes”. There are two Spanish voices, a man's and a woman's. When an English speaker names a verse, like “John 3:16”, Hear Church uses the published wording of the Reina-Valera 1909.",
    speaker: "Yes. This is the common case in a bilingual church: one Sunday the preacher speaks English, the next a guest speaks Spanish. The person at the computer switches the speaker's language to Spanish. Hear Church then adds an English translation, and Spanish-speaking members are told to listen in the room.",
  },
  ru: {
    title: "Russian Church Translation, Live on Every Phone | Hear Church",
    description: "Live Russian translation for church services. Russian-speaking members read Cyrillic captions and hear a Russian voice on their own phones during the sermon.",
    h1: "Live Russian translation for your church service",
    short: "Cyrillic captions and two voices. The speaker can talk in Russian too.",
    sample: "Russian voice: Denis (CC0)",
    lede: "Hear Church translates your service into Russian as it is spoken, for the members who follow a sermon best in Russian.",
    who: "Russian reaches further than Russia. Families from Ukraine, Belarus, Moldova, Kazakhstan, Central Asia and the Baltic countries often share it, even when it isn't their first language. In many congregations it is the older members who need it most: people who moved as adults, who can shop and work in English, and who still pray in Russian.",
    hears: "A Russian listener scans your QR code, picks Русский and puts in headphones. Russian captions appear on the phone and a Russian voice reads them, a few seconds behind the speaker. Everything is written in Cyrillic, names included, in clear standard Russian that addresses the congregation as “вы”. There are two Russian voices, both men's. When an English speaker names a verse, like “John 3:16”, Hear Church uses the published wording of the Russian Synodal Bible.",
    speaker: "Yes. A visiting pastor or a member can speak in Russian. The person at the computer switches the speaker's language to Russian. Hear Church then adds an English translation, and Russian-speaking members are told to listen in the room. Ukrainian is a separate language in Hear Church, so a congregation with both can turn on both.",
  },
  pt: {
    title: "Portuguese Church Translation for Brazilian Members | Hear Church",
    description: "Live Portuguese translation for church services. Members read captions and hear a Brazilian Portuguese voice on their own phones, seconds behind the speaker.",
    h1: "Live Portuguese translation for your church service",
    short: "Brazilian Portuguese, with captions and two voices. The speaker can talk in Portuguese too.",
    lede: "Hear Church translates your service into Portuguese as it is spoken, and members listen on their own phones.",
    who: "Most Portuguese-speaking members in English-speaking congregations are Brazilian, and Hear Church speaks Brazilian Portuguese. Members from Portugal, Cape Verde, Angola and Mozambique will understand it, and they will notice Brazilian words and the Brazilian accent of the voice. New arrivals often understand Spanish a little and English less, so being sent to the Spanish service doesn't really serve them.",
    hears: "A Portuguese listener scans your QR code, picks Português and puts in headphones. Portuguese captions appear on the phone and a Portuguese voice reads them, a few seconds behind the speaker. The wording is clear, simple Brazilian Portuguese, and it speaks to the congregation as “vocês”. There are two Portuguese voices, both men's. Bible verses are translated like the rest of the sermon, so a verse may not match the words in a member's own Bible.",
    speaker: "Yes. A Brazilian guest preacher or a member can speak in Portuguese. The person at the computer switches the speaker's language to Portuguese. Hear Church then adds an English translation, and Portuguese-speaking members are told to listen in the room.",
  },
  uk: {
    title: "Ukrainian Church Translation, Live in Your Service | Hear Church",
    description: "Live Ukrainian translation for church services. Ukrainian members read captions and hear a Ukrainian voice on their own phones while the sermon is preached.",
    h1: "Live Ukrainian translation for your church service",
    short: "Standard Ukrainian, with captions and two voices. The speaker can talk in Ukrainian too.",
    lede: "Hear Church translates your service into Ukrainian as it is spoken, so Ukrainian families can follow from the first Sunday they visit.",
    who: "Many congregations have welcomed Ukrainian families in the last few years, often mothers, children and grandparents who arrived with little English. Many of them understand Russian too. That doesn't mean they want to worship in it. Hear Church offers Ukrainian as its own language, separate from Russian, and each listener picks the one they want.",
    hears: "A Ukrainian listener scans your QR code, picks Українська and puts in headphones. Ukrainian captions appear on the phone and a Ukrainian voice reads them, a few seconds behind the speaker. The wording is clear, standard Ukrainian, not Russian and not a mix of the two, written in Cyrillic with names included. There are two Ukrainian voices, a woman's and a man's. Bible verses are translated like the rest of the sermon.",
    speaker: "Yes. A Ukrainian pastor or a member sharing their story can speak in Ukrainian. The person at the computer switches the speaker's language to Ukrainian. Hear Church then adds an English translation, and Ukrainian-speaking members are told to listen in the room.",
  },
  fa: {
    title: "Persian (Farsi) Church Translation, Live | Hear Church",
    description: "Live Persian (Farsi) translation for church services. Persian-speaking members read captions in Persian script and hear a Persian voice on their own phones.",
    h1: "Live Persian (Farsi) translation for your church service",
    short: "Farsi, with captions in Persian script and two voices. The speaker can talk in Persian too.",
    lede: "Hear Church translates your service into Persian, also called Farsi, as it is spoken. Members follow on their own phones.",
    who: "Persian-speaking members are mostly from Iran. Dari speakers from Afghanistan can usually follow it too, though some words differ. Many are new to church and new to the country at the same time, so they are learning the language of the place and the language of the faith together. A sermon they can fully understand matters a great deal to someone in that position.",
    hears: "A Persian listener scans your QR code, picks فارسی and puts in headphones. Captions appear in Persian script and a Persian voice reads them, a few seconds behind the speaker. Names are written in Persian script too. There are two Persian voices, both men's. When an English speaker names a verse, like “John 3:16”, Hear Church uses the published wording of the Old Persian Version of the Bible.",
    speaker: "Yes. A Persian-speaking pastor or a member can speak in Persian. The person at the computer switches the speaker's language to Persian. Hear Church then adds an English translation, and Persian-speaking members are told to listen in the room.",
  },
  ne: {
    title: "Nepali Church Translation, Live on Every Phone | Hear Church",
    description: "Live Nepali translation for church services. Nepali-speaking members read Devanagari captions and hear a Nepali voice on their own phones during the sermon.",
    h1: "Live Nepali translation for your church service",
    short: "Devanagari captions and one voice. The speaker can talk in Nepali too.",
    lede: "Hear Church translates your service into Nepali as it is spoken, and Nepali-speaking members listen on their own phones.",
    who: "Nepali is spoken by families from Nepal and by Bhutanese families who lived for years in refugee camps in Nepal before they were resettled. In many of these families the grandparents speak little English and the grandchildren speak little else. A bilingual member who interprets for the elders every week gets tired, and misses the sermon too.",
    hears: "A Nepali listener scans your QR code, picks नेपाली and puts in headphones. Nepali captions appear in Devanagari script and a Nepali voice reads them, a few seconds behind the speaker. There is one Nepali voice, a man's. Names are written in Devanagari. Bible verses are translated like the rest of the sermon. The voice helps elders who never learned to read well, and the captions help anyone who is hard of hearing.",
    speaker: "Yes. A Nepali pastor or elder can speak in Nepali. The person at the computer switches the speaker's language to Nepali. Hear Church then adds an English translation, and Nepali-speaking members are told to listen in the room.",
  },
  vi: {
    title: "Vietnamese Church Translation, Live in Your Service | Hear Church",
    description: "Live Vietnamese translation for church services. Vietnamese members read captions and hear a Vietnamese voice on their own phones, seconds behind the speaker.",
    h1: "Live Vietnamese translation for your church service",
    short: "Captions and one voice. The speaker can talk in Vietnamese too.",
    lede: "Hear Church translates your service into Vietnamese as it is spoken, so Vietnamese members follow on their own phones.",
    who: "Vietnamese congregations often span three generations: grandparents who arrived decades ago, parents who work in both languages, and children who prefer English. In a mostly English-speaking church it is the oldest members who are left out, and they are often the most faithful in attending. Vietnamese is also a tonal language with its own marks on nearly every word, so captions need to be written properly to be readable.",
    hears: "A Vietnamese listener scans your QR code, picks Tiếng Việt and puts in headphones. Vietnamese captions appear on the phone, with their tone marks, and a Vietnamese voice reads them, a few seconds behind the speaker. The wording addresses the congregation as “các anh chị em”. There is one Vietnamese voice, a woman's. When an English speaker names a verse, like “John 3:16”, Hear Church uses the published wording of the Vietnamese Bible 1923.",
    speaker: "Yes. A Vietnamese pastor or a member can speak in Vietnamese, which lets the English-speaking grandchildren follow their grandparents' church. The person at the computer switches the speaker's language to Vietnamese. Hear Church then adds an English translation, and Vietnamese-speaking members are told to listen in the room.",
  },
  zh: {
    title: "Chinese (Mandarin) Church Translation, Live | Hear Church",
    description: "Live Chinese translation for church services. Members read captions in Simplified Chinese and hear a Mandarin voice on their own phones during the sermon.",
    h1: "Live Chinese translation for your church service",
    short: "Mandarin voice and Simplified Chinese captions. The speaker can talk in Chinese too.",
    lede: "Hear Church translates your service into Chinese as it is spoken. Members read it and hear it on their own phones.",
    who: "Chinese-speaking members include students and visiting scholars, young families, and parents who come for months at a time to help with grandchildren. They come from mainland China, Taiwan, Malaysia, Singapore and elsewhere, and they don't all speak the same Chinese at home. What most of them share is Mandarin and the written language.",
    hears: "A Chinese listener scans your QR code, picks 中文 and puts in headphones. Captions appear in Simplified Chinese characters and a Mandarin voice reads them, a few seconds behind the speaker. There is one Chinese voice, a woman's. Names are written in Chinese characters. Hear Church doesn't offer a Cantonese voice or Traditional characters. When an English speaker names a verse, like “John 3:16”, Hear Church uses the published wording of the Chinese Union Version.",
    speaker: "Yes. A Chinese-speaking pastor or member can speak in Chinese. The person at the computer switches the speaker's language to Chinese. Hear Church then adds an English translation, and Chinese-speaking members are told to listen in the room.",
  },
  en: {
    title: "English Translation for Services in Another Language | Hear Church",
    description: "Live English translation for church services held in another language. English speakers read captions and hear an English voice on their own phones.",
    h1: "Live English translation for your church service",
    short: "For services held in another language. Captions and two voices.",
    lede: "When your service is in another language, Hear Church translates it into English as it is spoken, for the people in the room who need English.",
    who: "Not every congregation worships in English. In a Spanish, Vietnamese or Russian-speaking church, the people who can't follow are often the youth who grew up here, a husband or wife who married into the community, and visitors from the neighborhood. An immigrant church that wants to keep its young people, and to welcome its neighbors, needs the sermon to reach them too.",
    hears: "An English listener scans your QR code, picks English and puts in headphones. English captions appear on the phone and an English voice reads them, a few seconds behind the speaker. There are two English voices, a man's and a woman's. In a service where the speaker talks in English, members who chose English are told to listen in the room.",
    speaker: `Yes. English is the usual language at the pulpit, and Hear Church translates it into every language you turn on. When a speaker talks in another language instead, the person at the computer switches the speaker's language, and Hear Church adds an English translation. The speaker can talk in ${SPEAKER_LIST}.`,
  },
};

const words = (c) => [c.lede, c.who, c.hears, c.speaker].join(" ").split(/\s+/).length;

export const LANGUAGE_PAGES = LANGUAGES.map((l) => {
  const copy = COPY[l.code];
  // A language added to languages.js needs its own page copy, 150 to 300 words of it: fail the build, not the page.
  if (!copy) throw new Error(`language-pages.js has no copy for ${l.name}`);
  if (words(copy) < 150 || words(copy) > 300) throw new Error(`${l.name} page copy is ${words(copy)} words, not 150 to 300`);
  return { ...l, ...copy, slug: l.name.toLowerCase(), href: `/languages/${l.name.toLowerCase()}`, words: words(copy) };
});
