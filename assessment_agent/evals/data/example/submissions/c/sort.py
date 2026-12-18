import sys
nums = [int(x) for x in sys.stdin.read().split()]
for i in range(len(nums)):
    for j in range(len(nums) - 1 - i):
        if nums[j] > nums[j + 1]:
            nums[j], nums[j + 1] = nums[j + 1], nums[j]
print(" ".join(map(str, nums)))
