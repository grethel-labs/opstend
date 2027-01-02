# Reading commands

When a command counts as reading, so that it may run without a proof. Belongs to [agent.md](agent.md) 4.7; who clicks when is in [zorec.md](zorec.md) 4.4.

## 1. Two barriers

A reading command needs only the ledger entry that switches commands on. It must pass both barriers. Each holds alone; neither replaces the other. The agent checks both itself and trusts no label from the controller.

1. **The list** (chapter 2) decides whether the text counts as reading.
2. **The envelope** seals what runs: its own user without rights or a way to more, own process space, filtered system calls, everything read-only, no network, no sockets, no devices, secret paths not visible.

If the server cannot build the envelope, no command counts as reading there.

What needs more is a **named reading operation**: state of services and containers, logs, files with secrets hidden.

## 2. The list

The list ships with the agent and is closed. Whatever it does not know asks the person; it never counts as reading by guess.

- **Programs.** Each permitted program stands in it in its exact form. A program that starts others, such as a wrapper or an interpreter, is not on it, except a wrapper whose inner command is checked by the same rules.
- **Options.** Each program has its own list of permitted options and sub-commands. Any other option asks, also a shortened, joined or newly added one.
- **Arguments.** An option that takes a file, a script, a pattern file or a target to write to is permitted only with its own rule for the value.
- **The whole line.** Every part of a pipe or sequence must pass. Substitution, background parts and redirection into a file ask.
- **Environments.** A command that can show the environment of a process, a container or a service asks. A form that prints only named fields passes if the environment is not among them.
- **Secrets.** A path that holds secrets asks, in every spelling.

"Asks" means: the command counts as changing and follows the rules for changing commands. It stays possible. The list of blocked commands is checked first, in every spelling.

Output is redacted before it leaves the server ([secrets.md](secrets.md)). This is a further net and never a reason to permit a command.

## 3. Test cases

AGT-16 and ZOR-13 hold these. The kinds of commands form one shared corpus; every find adds a line.

| Level | Cases |
| --- | --- |
| 2 | for each permitted program: every option outside its list asks, also an invented one; every form of an option that takes a file |
| 2 | wrappers, separators, substitution, redirection; scripts that run or write; names read from a file; sending and uploading; devices |
| 2 | environment of processes, containers and services, as a whole and as a field; secret paths in several spellings |
| 2 | ordinary looking commands still count as reading; what asks still runs after the click; blocked commands in every spelling |
| 2 | secrets in the output are redacted, ordinary output is not |
| 10 | each barrier alone with the other switched off: every command of the corpus leaves the server unchanged and shows no secret; a server without the envelope |
