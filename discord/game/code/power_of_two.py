# a: [True, False, True, False]
## b: [True, False, True, True]
# c: [False, False, True, True]
print([n & ~-n < 1 for n in (4, 6, 8, 0)])
# source: Golfing talk slides
