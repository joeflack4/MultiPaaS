// Made-up documentation for a made-up app, Benchtop: booking for a shared workshop.
export const pages = [
  { slug: 'Getting-started', title: 'Getting started', parent: null, position: 0, summary: 'Join, do the safety induction and book your first bench.', sections: [
    ['getting-started', 'Getting started', 1, `Benchtop is how members book a place in the workshop. Everything starts with [a membership](/#help/Memberships) and [a safety induction](/#help/Inductions).`],
    ['your-first-visit', 'Your first visit', 2, `1. **Sign in** with the address you joined with.
2. **Book an induction.** You need it once, before any bench can be booked.
3. **Book a bench.** See [booking a bench](/#help/Booking/book-a-bench).
   - Bring closed shoes.
   - Tie back long hair.
4. **Check in** at the screen by the door.`],
    ['opening-hours', 'Opening hours', 2, `| Day | Open | Staffed |
|---|---|---|
| Monday to Friday | 08:00 to 22:00 | 17:00 to 22:00 |
| Saturday | 09:00 to 18:00 | All day |
| Sunday | 10:00 to 16:00 | All day |`],
    ['the-floor', 'The floor', 2, `![A plan of the workshop floor: wood benches, metal benches and the finishing room](/images/floor-plan.svg)`],
  ] },
  { slug: 'Booking', title: 'Booking a bench', parent: null, position: 1, summary: 'How to book, change and check in.', sections: [
    ['booking-a-bench', 'Booking a bench', 1, `A booking holds one bench for you, in slots of 2 hours. You can have up to **3 bookings** ahead of you at a time.`],
    ['book-a-bench', 'Book a bench', 2, `1. Open **Book**.
2. Pick a day, then a bench type: *wood*, *metal* or *electronics*.
3. Pick a free slot and choose **Confirm**.

You get an email with your bench number. If nothing is free, choose **Tell me if one frees up**.`],
    ['change-a-booking', 'Change a booking', 2, `Open **My bookings**, choose the booking and then **Move**. Moving is free up to 24 hours before. After that, see [cancelling and refunds](/#help/Cancelling).`],
    ['calendar-feed', 'Calendar feed', 2, `Add your bookings to your own calendar with your private feed address:

\`\`\`
https://benchtop.example/calendar/YOUR-KEY.ics
\`\`\`

> Anyone who has the address can see your bookings, so keep it to yourself.`],
  ] },
  { slug: 'Cancelling', title: 'Cancelling and refunds', parent: 'Booking', position: 0, summary: 'What you get back, and when.', sections: [
    ['cancelling-and-refunds', 'Cancelling and refunds', 1, `You can cancel any booking from **My bookings**. What you get back depends on how early you do it.`],
    ['what-you-get-back', 'What you get back', 2, `| When you cancel | You get back |
|---|---|
| More than 24 hours before | The whole fee, as credit |
| 2 to 24 hours before | Half the fee, as credit |
| Less than 2 hours before | Nothing |`],
    ['refunds-to-your-card', 'Refunds to your card', 2, `Credit is the usual way. A refund to your card is possible if the *workshop* cancels your booking: it arrives in 5 to 10 working days.`],
  ] },
  { slug: 'Memberships', title: 'Memberships', parent: null, position: 2, summary: 'Day passes, monthly and yearly.', sections: [
    ['memberships', 'Memberships', 1, `There are three ways to use the workshop.`],
    ['plans', 'Plans', 2, `- **Day pass:** one day, any free bench.
- **Monthly:** 40 bench hours a month.
- **Yearly:** 40 bench hours a month, and two months free.`],
    ['pause-or-leave', 'Pause or leave', 2, `Open **Account**, then **Membership**. A pause lasts up to 3 months. Leaving stops the next payment; the time you paid for stays yours. More on [bookings you no longer need](/#help/Cancelling/what-you-get-back).`],
  ] },
  { slug: 'Safety', title: 'Safety', parent: null, position: 3, summary: 'The rules that keep everyone in one piece.', sections: [
    ['safety', 'Safety', 1, `Read this once. Staff may ask you to stop if a rule isn't followed.`],
    ['the-rules', 'The rules', 2, `- Eye protection at every machine.
- No gloves near anything that spins.
- Clean the bench before your slot ends.`],
  ] },
  { slug: 'Inductions', title: 'Safety inductions', parent: 'Safety', position: 0, summary: 'The one-hour course you need first.', sections: [
    ['safety-inductions', 'Safety inductions', 1, `An induction takes an hour and is free for members.`],
    ['book-an-induction', 'Book an induction', 2, `Choose **Book**, then **Induction**. They run on Tuesday evenings and Saturday mornings, with up to 6 people.`],
  ] },
]

export const config = {
  app: 'Benchtop',
  greeting: 'Hi! Ask me about booking, memberships or the workshop.',
  suggestions: ['How do I book a bench?', 'Can I get a refund if I cancel?', 'What are the opening hours?'],
  docs: { articles: pages.length, sections: pages.reduce((n, p) => n + p.sections.length, 0), revision: 'demo', synced_at: new Date().toISOString() },
  samples: [
    { title: 'Missed booking', message: "Hello, I couldn't make my slot yesterday because my train was cancelled. Can I have the money back?\n\nThanks, Robin" },
    { title: 'Pausing a membership', message: "Hi, I'm away for the summer. Can I stop paying for a while without losing my membership?" },
    { title: 'Not in the documentation', message: 'Could I get a refund to the moon colony account instead?' },
  ],
}
