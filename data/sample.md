# Sample placement prep notes (replace with your own material)

## Deadlock in Operating Systems

A deadlock is a situation where a set of processes are blocked because each process holds a resource and waits for another resource held by a different process. None of them can proceed.

Four conditions must hold together for a deadlock: mutual exclusion, hold and wait, no preemption, and circular wait. Breaking any one of these prevents deadlock.

Common ways to handle deadlock are prevention, avoidance (for example the Banker's algorithm), detection and recovery, and ignoring it (the ostrich approach used by most general-purpose operating systems).

## Normalization in DBMS

Normalization is the process of organising a database to reduce redundancy and avoid update anomalies. 1NF requires atomic values in every column. 2NF removes partial dependency on part of a composite key. 3NF removes transitive dependency between non-key columns.

Interviewers often ask for a simple example: a table that stores student details and department details together should be split so department data is stored once.

## Behavioural answers with the STAR method

STAR stands for Situation, Task, Action, Result. Start by describing the context briefly, state your responsibility, explain the specific steps you took, and end with a measurable result. Keep the answer under two minutes and use "I" instead of "we" when describing your own actions.

## DSA preparation roadmap

Start with arrays and strings, then move to hashing, two pointers and sliding window. After that cover linked lists, stacks and queues, recursion and backtracking, trees, graphs and finally dynamic programming. Solve problems daily and revisit the ones you got wrong after a week.