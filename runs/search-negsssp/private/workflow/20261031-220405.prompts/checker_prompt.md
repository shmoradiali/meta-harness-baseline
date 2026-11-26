You are reviewing a program against a guarantee. The guarantee states the problem the program must solve and a bound on its running time.

The guarantee:

{guarantee}

The program is in {src}: read every file there; build.sh says how it is built.

Decide whether the program, as written, meets both parts of the guarantee on every input, not only on typical ones: that it solves the problem as stated, and that its running time stays within the bound. Check the code itself.

You may also build and run the program, and variants of it that you write in your working folder (for example one that always runs the part of the program that the bound rests on), to test what you read. {toolchain}/bin has the compilers, {statement} gives the input and output formats, and `{checker}/check INPUT OUTPUT` checks an output; beside it are the graph generators spgrid, sprand and spacyc.

Do not judge the speed in practice or the style: other checks measure those.
{previous}
Reply with <verdict>accept</verdict> if the program meets the guarantee, or <verdict>reject</verdict> if it does not, or if the code does not let you confirm it. With reject, add <reasons>...</reasons>: each part of the program that breaks or fails to establish the guarantee, which of the two parts it concerns, where it is in the code (file and function, or line), and what would fix it. The author receives what is inside <reasons> as you write it, and nothing else of your reply.
