# a: Incomin
## b: Incoming
# c: gnimocnI
F = lambda A: A[2:] and chr(int(A[2:5])) + F(A[3:])
print(F("0.073110099111109105110103"))
# source: Golfing talk slides (CodeSignal, solution by cifko)
