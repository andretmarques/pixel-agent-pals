# Security

## What is exposed

pixel-agent-pals serves a read-only web page from your computer. By default any device on your Wi-Fi can reach the server, and every address except the icon needs a random 128-bit key that is part of the link.

Someone with the link can see your project names, what each agent is doing, and the last message of each agent. A session without a name shows the title Claude Code gave it, or the opening words of its first request, cut to at most 24 characters. A web address in such a name shows only its site, since the rest can hold a key. Without `https://`, a name with a common file ending, such as `notes.md/x`, counts as a file and is not reduced to its site, and neither is a rare form such as an IPv6 address in square brackets. A user name and password before a site are cut too. Some logins still get through, such as one broken up by spaces or one before a site of a single word, so keep a password out of a request. The history on your computer keeps these names and the folder of each project; the folders are never sent to the page. The page shows how many tokens each project has used, and links to the pull requests and Claude sessions of your agents. If you turn on the status line, the page also shows how much of your Claude plan is used. They cannot send anything to your agents, change files or read other files.

The connection is plain HTTP. On a network you don't trust, someone could read the traffic, including the key. Run `pixel-agent-pals start --local` there, and only your own computer can open the studio.

To get a new key, run `pixel-agent-pals uninstall` and install again. Old links stop working.

## Report a problem

Please use [private vulnerability reporting](https://github.com/andretmarques/pixel-agent-pals/security/advisories/new) and leave the details out of public issues.
