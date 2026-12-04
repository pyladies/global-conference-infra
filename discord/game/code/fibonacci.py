# a: 13
## b: 8
# c: 6
a, b = 0, 1
for _ in range(6):
    a, b = b, a + b
print(a)
# source: original example
