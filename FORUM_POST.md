# AZBilliards draft

Post it yourself, from your own account. It reads as a person who plays pool and
built something, which is what it is — and that is the only version that works in
a forum. Edit freely; the parts worth keeping are the honesty about limitations
and the explicit ask for criticism.

Suggested section: **Main Forum** or **Ask The Pros / General**.

---

**Subject:** I built an open pool rating system from 70,000 tournament matches — please tell me where it's wrong

---

I've been curious for a while about how rating systems actually work, so rather
than keep guessing I built one and published the whole thing.

It's at **ghostrating.com**. Free, no account, nothing to sign up for.

**What it does**

It reads finished tournament results — about 70,000 matches and 460,000 racks so
far — and fits a Bradley-Terry model to them. Same family of maths FargoRate
uses, and I deliberately kept the same scale convention, so 100 points means 2:1
odds in a single game. A number that meant something different from the one
people already know would be useless.

It'll tell you a player's rating, their head-to-head record against anyone
they've played more than once, and what a fair race between any two players looks
like. There's also a page where you can enter matches you've played against
anyone already rated and get your own number out of it.

**Why I'm posting**

The method is completely public — the code, the solver, the decay, the accuracy
testing, all of it on GitHub. So it can actually be checked, which is the point.
I'd rather find out what's wrong with it from people who know the game than keep
polishing it on my own.

A few things I already know are wrong or thin, so nobody has to waste time
telling me:

- **The data leans European.** Anything published openly gets picked up; a lot of
  US league play doesn't, so plenty of good American players are missing or have
  thin records.
- **FargoRate has far more data than this.** Millions of games against my 70,000,
  and they cover ordinary league players I'll probably never see. If your league
  uses Fargo, use your Fargo rating — it's built on more of your own results than
  I'll ever have.
- **The top of my board isn't right yet.** I've got some very good regional
  players sitting above people who'd beat them, because the model knows the
  regional guys much better. I know why it happens and I'm working on it.

**What I'd genuinely like to know**

1. Look up players you know well. Where does the ordering look wrong to you?
2. Does the fair-race chart match what you'd actually spot someone?
3. Anything obviously daft that I've missed because I'm too close to it?

Accuracy so far, tested properly: fit on matches up to a cutoff date, then
predict matches played after it that the model has never seen. It picks the
winner about 69% of the time, and when it says 70% the favourite wins about 70%.
The test is in the repo if you want to run it yourself.

Happy to explain any part of the maths, and happier still to be told it's wrong.
