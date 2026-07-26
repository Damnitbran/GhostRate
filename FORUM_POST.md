# AZBilliards draft

Post this yourself once your account is approved. Two notes before you do:

1. Your account is still awaiting admin approval, so a new thread now would be
   blocked or queued. A brand new unapproved account posting a link to its own
   site is the exact pattern admins reject as spam.
2. Get a handful of ordinary posts in first. Answer a cue question, argue about
   a match. Ten posts of normal participation and this reads as "a regular here
   built something". Zero posts and it reads as an advert.

Section: **Main Forum**.

---

**Subject:** Built an open pool rating system, looking for people to poke holes in it

---

I got curious about how rating systems actually work and ended up building one
instead of just wondering about it. It's at ghostrating.com. Free, no signup,
nothing to buy.

It reads finished tournament results, about 73,000 matches so far, and fits a
Bradley Terry model to them. Same general math Fargo uses. I kept the same scale
on purpose so 100 points still means 2 to 1 odds in a game. Felt pointless to
invent a number that meant something different from the one everybody already
knows.

You can look up a player, see their head to head record against anyone they've
played more than once, and get a fair race for any matchup. There's also a
tournament simulator that runs a bracket 10,000 times and gives everybody their
actual chance of winning it. That one surprised me. The best player in a 16 man
field only takes it about a quarter of the time, which means the field beats the
favorite three times out of four. Makes sense once you see it, but I'd never
seen anyone put a number on it.

Reason I'm posting is the whole method is public. Code, the solver, the decay,
the accuracy testing, all of it. So it can actually be checked instead of just
believed. I'd rather find out what's wrong with it from people who know the game
than keep poking at it on my own.

Stuff I already know is off, so nobody wastes their time telling me:

The data leans European. Anything published openly gets picked up, and a lot of
US league play isn't, so plenty of good American players are missing or have
thin records.

Fargo has way more data than I do. Millions of games against my 73,000, and they
cover regular league players I'll probably never see. If your league uses Fargo,
use your Fargo rating. It's built on a lot more of your own results than I'll
ever have.

The top of my board still isn't right. I've got some strong regional players
sitting above guys who would beat them, because the model knows the regional
guys much better than it knows the travelers. I know why it happens and I'm
working on it.

What I'd actually like to know:

Look up players you know well. Where does the order look wrong to you?

Does the fair race chart match what you'd really spot somebody?

Anything obviously dumb I've missed because I'm too close to it?

On accuracy, for what it's worth, I tested it the honest way. Fit it on matches
up to a cutoff date, then had it predict matches played after that which it had
never seen. It picks the winner about 69% of the time, and when it says 70% the
favorite wins about 70%. The test is in the repo if anybody wants to run it
themselves.

Happy to explain any of the math. Happier to be told it's wrong.
