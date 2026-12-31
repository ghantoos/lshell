# Security Policy

## Reporting Security Issues

The **lshell** team takes security vulnerabilities seriously and appreciates responsible disclosure. To report a security issue, please contact us via **ghantoos@ghantoos.org**.

We will acknowledge receipt of your report and provide updates on our progress. You may be asked for additional information or assistance as we work toward a resolution.

## Scope

lshell limits what a user can do by typing commands or sending files. It is one layer of protection: use it with file permissions, sudoers and the options of sshd.

We treat as a vulnerability, and fix with priority, a way for a restricted user to run a program that is not allowed, to become another user, or to reach files outside `path`, with the default `runtime_executor` and a configuration that follows the manual.

These are known limits, which we improve in normal releases:

- `runtime_executor : bash_compat` is less strict than the default.
- lshell checks the arguments of a command, not the files that an allowed program opens by itself.
- Programs listed in `allowed_shell_escape` can run other programs.
- lshell trusts the configuration files, the administrator, and the environment that the login gives it.
- A user can use up their own resources.
