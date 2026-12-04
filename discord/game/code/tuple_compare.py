# a: True
## b: False
# c: TypeError
i, j, k = 42, "dog", [1, 2, 3]
print((i, j, k) == (42, "dog", (1, 2, 3)))
# source: Golfing talk slides
