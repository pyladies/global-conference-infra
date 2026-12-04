# a: 8
## b: 7
# c: 10
f = lambda s: len({*s.upper()} - {*s.lower()}) / 26
print(round(f("hello world") * 26))
# source: https://codegolf.stackexchange.com/questions/187207/alphabet-completion-rate
